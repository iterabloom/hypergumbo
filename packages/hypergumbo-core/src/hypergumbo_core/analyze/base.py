# SPDX-License-Identifier: AGPL-3.0-or-later
"""Base classes and utilities for language analyzers.

This module provides shared infrastructure for all language analyzers, so
the analyzer modules spread across the ``hypergumbo-lang-*`` packages do
not each carry their own copy.

Shared Components
-----------------
- **TreeSitterAnalyzer**: the analyzer base class itself, at the end of
  this module. It encapsulates the two-pass architecture every tree-sitter
  analyzer follows — Pass 1 extracts symbols per file, Pass 2 resolves calls
  and imports against the global symbol registry — plus grammar loading,
  file discovery, graceful degradation when a grammar is unavailable, and
  result assembly. Most subclasses override the language-specific extraction
  hooks and inherit the orchestration, but a minority of subclasses (go,
  java, js_ts, csharp, kotlin, php and ruby among them) override
  ``analyze()`` with their own loop and never reach
  ``_analyze_body``, so the per-file and between-pass steps described next
  apply only to the subclasses that run it, directly or through
  ``super().analyze`` (as cpp, dart, elixir and scala do).
  Per file, Pass 1 parses through the ``parse_source`` hook (an override may
  rewrite the bytes, length-preserving, for a grammar that lags its
  language; Pass 2 re-parses the stored bytes through it too), records a tree that needed error recovery in
  ``limits.failed_files`` (``record_partial_parse``), and fills any unset
  ``shape_id`` (``stamp_shape_ids``, from the symbol's ``shape_from``
  source when the analyzer gave one, else its ``node_for_symbol`` node)
  and ``docstring`` (``extract_doc_comment``, for symbols mapped in
  ``node_for_symbol``), with ``populate_docstrings_from_tree`` finding the
  declaration node by position for the rest. It then drops those nodes
  (``FileAnalysis.release_tree_nodes``): a node keeps its whole tree alive,
  and the analysis is kept until Pass 2, which parses the file again.
  Pass 2 runs ADR-0015 dataflow
  annotation (``annotate_dataflow``) over each file's edges whenever the
  language has a dataflow config.
  Between the passes ``analyze()`` merges per-file Pass 1 registries into
  repo-wide ones Pass 2 reads for receiver typing: ``class_field_types``
  (class -> field -> type) and ``method_return_types`` (qualified method ->
  return type), with the language's library signatures
  (``load_library_signatures``) appended after the analysed rows so a
  declaration in the repository always wins. The global symbol registry is
  a ``HolderRegistry`` (from ``symbol_resolution``): it answers as a plain
  dict but keeps every declaration of a name, so the shared lookup reports
  a name several declarations hold as a tie instead of binding the one
  registered last. Before each file of Pass 2 a ``NameResolver`` is told
  which file it is in (``current_file``), so the one tied declaration in
  the caller's own file can settle the tie. During Pass 2,
  ``file_symbols`` hands an analyzer every symbol of the current file,
  where the name-keyed ``symbol_by_name`` keeps only one per name.
  After ``post_process``, ``claim_declaration_silence`` records why a run
  that read files emitted nothing: ``no_candidate_construct`` when Pass 1
  declared nothing, ``candidates_unresolved`` when post-processing dropped
  what it declared; eight analyzers that override ``analyze()`` with their
  own loop (csharp, go, json_config, kotlin, latex, proto, ruby, vue) call
  the same helper.
  When the grammar is unavailable the run is returned skipped with
  ``skip_reason_code=DEPENDENCY_UNAVAILABLE``.
  Each file of each pass runs inside ``skipping_failed_file``: an exception
  while one file is read (``RecursionError`` included; memory exhaustion and
  a broken catalogue excluded) skips that file instead of ending the pass. It
  is recorded in ``limits.failed_files`` with an ``analysis_error`` reason
  naming the step, the exception and the innermost frame, and a line goes to
  stderr. A file whose Pass 1 raised adds no symbol and is counted skipped;
  one whose Pass 2 raised keeps its symbols and adds no edge or usage
  context. Most analyzers with their own loop over files use the same guard;
  cmake, dockerfile, json_config, make, r_lang and xml_config catch what
  their first pass raises themselves, with a reason that lacks the
  ``analysis_error`` prefix, and gnuplot, manifest_targets and mermaid catch
  only a failed read. ``failed_file_summary`` is the end-of-run stderr line
  naming the files with an ``analysis_error`` record.
  Either pass may share its files among forked workers (``forked_workers``)
  when the subclass declares that it can: ``keeps_no_pass_state`` when it
  keeps nothing of its own between files; else ``declares_pass1_state``
  (with ``fresh_pass1_state`` and ``merge_pass1_state``) for Pass 1, and
  ``declares_pass2_facts`` (with ``pass2_facts``, ``extract_file_edges`` and
  ``merge_file_effects``) or ``pass2_file_tables`` for Pass 2. What a worker
  leaves on ``self`` without declaring it is lost. Results are added in file
  order, so the output is a serial run's. An analyzer with its own loop
  shares its files through ``files_in_workers`` and ``file_outcome``
  (``file_step`` and ``add_step`` for several steps per file) and sets
  ``own_loop_in_workers``.
- **AnalysisResult**: Universal result type returned by all analyzers
- **FileAnalysis**: Intermediate per-file analysis result
- **Tree-sitter helpers**: node_text (slices the source bytes),
  node_own_text (decodes ``node.text``, None-safe), find_child_by_type,
  find_child_by_field, and the non-recursive walkers ``iter_tree`` and
  ``iter_tree_with_context`` (which also yields each node's nearest
  enclosing context node), safe on nesting deeper than Python's recursion
  limit
- **ID generation and stable identity**: ``make_symbol_id`` / ``make_file_id``
  build node ids. Two declarations with one name and one kind on one line
  would share an id, so a later one at another start column gets
  ``@<column>`` in its name slot (``distinguish_same_line_id``, applied as
  symbols are added by ``FileAnalysis.add_symbol`` or afterwards by
  ``distinguish_same_line_ids``; ``id_with_column`` writes the suffix). The
  same node emitted twice at one column keeps its id, so the validator still
  reports it. A separate layer builds the content-addressed
  ``stable_id`` that survives re-analysis. ``assemble_stable_id`` is the
  construction chokepoint (ADR-0035 §1), with typed and route-shaped variants
  (``make_typed_stable_id``, ``make_route_stable_id``) and post-pass
  populators that fill or widen identity once the whole symbol set is known
  (``populate_kind_stable_ids``, ``populate_synthetic_class_b_identity``,
  ``widen_route_stable_ids``, ``dedup_logical_synthetic_identities``).
  Signature normalizers feed the typed variant so two spellings of one
  signature hash alike, and the typed variant hashes every text slot
  ``layout_free`` (one canonical spacing, and in the signature without the
  trailing commas and leading union bars a formatter adds), so reformatting
  moves no id. Their shared helpers (``strip_fqn_prefix``,
  ``split_params_top_level``, ``find_matching_paren``) keep distinct types
  distinct: a type is cut only at a qualifier, and a parameter list is split
  only at commas outside every bracket pair and string literal, except that
  a brace opening a parameter (Dart's ``{int a, int b}`` named-parameter
  group) is not treated as a pair, so its commas still split. A type name
  is written through the file's imports before it is hashed
  (``FileTypeNames``, set per file by ``resolving_type_names``), so an imported
  and a qualified spelling of one type hash alike.
- **Availability checking**: is_grammar_available
- **Memory-pressure guard**: ``_check_memory_pressure``
  (``memory_headroom.check_memory_pressure``) raises ``MemoryPressureError``
  between files when the headroom (a container's cgroup room included) is
  below ``HYPERGUMBO_MIN_MEMORY_MB``, rather than letting a large repo take
  the process down mid-analysis. The shared loop calls it per file in both
  passes, and ``skipping_failed_file`` calls it before each file's body, so
  the loops of their own that skip by it are guarded too. The error stops
  the whole run: no guard or orchestrator contains it, and the CLI exits
  with its own code.

Shared helpers
--------------
- **Enclosing-symbol lookup.** A call is credited to its enclosing
  declaration by POSITION, never by name, because names repeat within a
  file (two ``parse`` methods, ``#ifdef`` alternatives, per-arity
  clauses). ``symbols_at`` indexes symbols by declaration start position and
  ``symbol_declared_by`` maps a declaration node back to its symbol; every
  analyzer should credit calls this way, reading the file's symbols from
  ``TreeSitterAnalyzer.file_symbols``. A call in no function is not
  dropped: ``enclosing_declared_symbol`` anchors it on the nearest enclosing
  type declaration that has a symbol, and when there is none
  ``file_anchor_symbol`` supplies the anchor of last resort, the file node
  that ``make_file_id`` names. The one line-span variant is
  ``_innermost_callable_at``: ``emit_module_attribute_refs`` uses it to
  anchor a module-attribute read (a taint source) to the narrowest
  callable containing its line, over the ``enclosing_symbols`` its callers
  fetch with ``symbols_by_path_index`` / ``symbols_for_path`` (which tries
  each path spelling the caller passes, e.g. absolute and repo-relative).
- **File anchors.** ``synthesize_file_symbols_for_dangling_edges``,
  ``synthesize_file_anchors_for_node_bearing_paths`` and
  ``synthesize_file_anchors_for_paths`` mint real ``kind="file"`` Symbols
  for, respectively, dangling ``make_file_id`` edge endpoints, paths that
  have content nodes but no file anchor, and caller-selected additional
  files, so first-party files never become boundary nodes or rootless
  ``contains`` trees.
- **Edge and symbol minting.** ``make_unresolved_edge`` builds the standard
  unresolved call edge (dst ``{lang}:{module_hint}:0-0:{name}:unresolved``),
  or an unresolved ``instantiates`` edge when ``instantiates`` is set, and
  lists the tied declarations in ``meta["candidates"]`` when given them;
  ``refused_tie`` says when a lookup declined to choose among two or more
  declarations of the repository, so the analyzer emits the call unresolved
  with ``tie_candidates`` rather than dropping it (a dropped call reads as
  no call to every consumer); ``defer_bare_method_call`` decides when a
  bare / implicit-``this`` call must not bind to another class's method on
  short-name evidence, and is instead deferred to the ``inherited_calls``
  walker, and ``defer_unresolved_tie`` defers a tie among methods the same
  way; ``make_route_symbol``
  mints route-marker Symbols with canonical id, ``origin`` and
  ``origin_run_id``.
- **Call-site annotation.** ``emit_module_attribute_refs`` emits
  ``module_attr_ref`` edges for attribute reads on imported modules
  (``process.env.PATH``) that are not themselves callees;
  ``stamp_io_mode_from_call`` records a literal mode (``fopen(p, "w")``) as
  ``meta["io_mode"]`` on a call's edges, reduces a flag expression
  (``os.O_WRONLY|os.O_CREATE``) to ``"w"`` when any flag writes and ``"r"``
  otherwise, and stamps nothing for a variable or other non-literal
  argument; ``constructed_from_callee``
  renders an initializer's callee for ``Symbol.meta["constructed_from"]``.
- **Stable-id constructors.** Beyond the layer above:
  ``make_site_stable_id`` (SITE-axis identity for ``call_site`` stand-ins,
  folding in the declaring file), ``make_doc_symbol_ids`` (the ``id`` and
  ``stable_id`` pair for doc/markup/template symbols, minted together),
  ``make_declaration_stable_id`` (class / struct / enum / trait / protocol
  / contract), and the post-pass ``split_within_file_stable_id_collisions``,
  which re-mints the second and later same-file holders of one
  ``stable_id`` with an occurrence suffix. Also here: the per-kind
  ``make_{file,module,dependency,variable,export,project,interface,type}_stable_id``
  factories behind ``populate_kind_stable_ids``, ``make_doc_stable_id``,
  ``make_entry_stable_id`` (shader entry points), ``make_protocol_stable_id``
  (linker stand-ins) and ``make_synthetic_symbol_identity`` (Class-B
  stand-ins). ``is_table_kind`` tells a producer which of its kinds the
  backstop's table owns, ``floor_stable_id_key`` computes the backstop's
  floor key for every other kind (one definition, also read by
  ``spec_validator.compute_stable_id_stats``), and ``ancestor_labels``
  collects the enclosing scopes a producer hashes into its scope chain.
  ``tree_ancestors`` finds the nodes around a node by one walk down from the
  root (tree-sitter answers each ``parent`` by such a walk, so a climb costs
  the square of the depth), and ``TreeAncestors`` keeps its answers for the
  last few nodes an analyzer asks about.
- **Shape ids.** ``compute_shape_id`` is the one tree-sitter shape walker
  (spec §6 shape_id): it hashes, through ``mint_shape_id``, the
  ``cst_structure`` skeleton of one node or of a run of sibling nodes
  (``ShapeSource``), a skeleton without ``SHAPE_SKIP_TYPES``, punctuation
  or leaf text. ``stamp_shape_ids`` is the one per-file shape step:
  the base loop calls it, and so does an analyzer whose own loop keeps its
  nodes in a ``FileAnalysis`` (except ruby, which shapes each symbol by hand
  as it makes it); it never replaces a shape already set. For a grammar that
  spells control flow as plain symbols, the Clojure, Common Lisp, Elixir,
  Racket, Scheme and Wolfram analyzers set ``FileAnalysis.shape_keywords``
  and ``shape_keyword_heads`` (Common Lisp ``shape_keyword_casefold`` too),
  so a keyword in a form's head position keeps its text in the skeleton;
  the Fennel and Janet analyzers do not.
- **Smaller helpers.** ``make_module_import_dst`` and
  ``make_manifest_target_dst`` build well-formed dst ids for ``imports``
  edges and manifest ``defines_target`` edges; ``visibility_from_modifiers``
  and ``is_exported_from_modifiers`` read visibility and exported-ness from a
  modifier list; ``run_recording_log`` wraps a log so each line is also
  recorded on ``run.warnings``; ``html_element_tag`` and ``block_prelude``
  are the ``label_of`` callbacks ``ancestor_labels`` uses for HTML-family and
  block-bodied grammars.

Why This Design
---------------
Keeping one copy of each shared dataclass and helper here means helper
behavior is consistent across languages and a new analyzer only implements
its language-specific parsing logic; analyzers import the rest from this
module.
"""

from __future__ import annotations

import functools
import copy
import hashlib
import importlib.util
import os
import re as _re
import sys
import time
import traceback
import warnings
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import posixpath
from pathlib import Path
from collections.abc import Container, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, AbstractSet, Any, Callable, ClassVar, Dict, Iterator, Optional, Sized, Union, cast

from ..library_signatures import load_library_signatures
from ..dataflow import annotate_dataflow, get_dataflow_config
from ..discovery import find_files
from ..taxonomy import get_language
from ..paths import normalize_path
from ..run_status import count_parsed, count_step, stage_begin, stage_end
from ..ir import (
    PASS_VERSION, AnalysisRun, Edge, ExternalRef, NodeId, ShapeId, Span, StableId,
    Symbol, UsageContext, compute_config_fingerprint, compute_pass_version, make_pass_id,
    read_node_id,
)

# EXPLICIT re-export (the ``X as X`` form), not a plain import: ``--strict``
# forbids implicit re-export, and linkers and analyzers import this name from
# here. The
# sanitizer lives in ``ir`` because ``ir`` mints boundary ids too
# (``_canonical_external_id``) and importing it from here would be a cycle;
# ``analyze.base`` remains the producer-facing surface (INV-divuf).
from ..ir import sanitize_id_name_segment as sanitize_id_name_segment
from ..identity_schemes import (
    SCIP_STABLE_ID_PREFIX,
    SHAPE_ID_PREFIX,
    STABLE_ID_PREFIX,
    STAND_IN_FINGERPRINT_PREFIX,
)
from ..axis_meta_keys import write_meta_key
from ..call_constructs import require_declared as _require_declared_construct
from ..arguments import well_formed as _arguments_well_formed
from ..candidates import listed as _listed_candidates
from ..receiver_origin import well_formed as _origin_well_formed
from ..resolved_by import OWN_TYPE as _OWN_TYPE
from ..symbol_resolution import HolderRegistry, NameResolver
from ..tree_walk import iter_tree as iter_tree
from ..forked_workers import fork_map, worker_count
from ..tree_walk import iter_tree_with_context as iter_tree_with_context
from ..pass_silence import DEPENDENCY_UNAVAILABLE, silence_reason_for_candidates

# Memory safety: the guard and its error live in ``memory_headroom`` (every
# analysis loop reaches it, through ``find_files`` and ``skipping_failed_file``
# as well as the shared loop below); re-exported here, where analyzers and
# their tests import from.
from ..memory_headroom import MemoryPressureError as MemoryPressureError
from ..memory_headroom import check_memory_pressure as _check_memory_pressure


if TYPE_CHECKING:
    import tree_sitter

    from ..import_scope import ImportScope
    from ..scip.sites import SiteTable


@dataclass
class AnalysisResult:
    """Universal result type for all language analyzers.

    Every analyzer returns this one type; there is no per-language result
    class.

    Attributes:
        symbols: List of detected symbols (functions, classes, etc.)
        edges: List of relationships between symbols (calls, imports, etc.)
        usage_contexts: List of usage contexts for call-based pattern matching
        run: Provenance tracking for the analysis pass
        skipped: Whether the analysis was skipped (e.g., missing dependency)
        skip_reason: Human-readable reason for skipping
        skip_reason_code: The same fact on the closed pass-silence-reason axis
            (ADR-0056, WI-dukoh). One channel, two fields: ``skip_reason``
            keeps the payload a code cannot express (the pip command, the
            exception text) and this carries the classification a consumer can
            branch on without matching free-text spellings. Empty means the
            producer did not classify itself, which reads as ``unreported`` —
            never as ``no_candidate_files``, the most common value, which a
            permissive default would manufacture on its behalf.
    """

    symbols: list[Symbol] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)
    usage_contexts: list[UsageContext] = field(default_factory=list)
    run: AnalysisRun | None = None
    skipped: bool = False
    skip_reason: str = ""
    skip_reason_code: str = ""  # axis: pass-silence-reason
    dependency_manifest: object | None = None
    """Optional DependencyManifest from supply_chain.py.

    Language analyzers that parse dependency manifests (go.mod, package.json,
    Cargo.toml) can populate this field. Manifests are merged after all
    analyzers run and passed to ``create_boundary_nodes`` for tier
    classification of external references.
    """
    import_scopes: dict[str, "ImportScope"] = field(default_factory=dict)
    """What each file's imports bind, by the file's path (ADR-0064, piece b).

    The table an analyzer hands to the shared call-resolution pass: local name
    to the module and name it stands for. It and ``site_references`` are the
    per-file data that outlive the analyzer; everything else a linker knows
    comes from symbols and edges. ``collect_import_scopes`` gathers the tables of every analyzer
    and ``LinkerContext.import_scopes`` is where a linker reads them.
    """
    site_references: "SiteTable" = field(default_factory=dict)
    """What a semantic backend's index references at each token, by file
    (:mod:`hypergumbo_core.scip.sites`). Handed over by the scip-typescript
    backend; ``collect_site_references`` gathers it and
    ``LinkerContext.site_references`` is where the site-resolution linker
    reads it. Empty for every other analyzer.
    """


#: What a forked worker sends back for one file of Pass 2
#: (``TreeSitterAnalyzer._pass2_in_workers``): the file's edges, usage
#: contexts and effects (``None`` when the file raised), then the failed-file
#: records and the warnings the file added to the worker's copy of the run.
_Pass2Outcome = tuple[
    "Optional[tuple[list[Edge], list[UsageContext], Any]]",
    "list[Dict[str, str]]",
    "list[str]",
]


#: What a forked Pass-1 worker sends back for one file
#: (``TreeSitterAnalyzer._pass1_in_workers``): its ``(analysis, aliases,
#: source)`` entry (``None`` when the file was skipped), then the failed-file
#: records and the warnings the file added to the worker's copy of the run.
_Pass1Outcome = tuple[
    "Optional[tuple[FileAnalysis, dict[str, str], bytes]]",
    "list[Dict[str, str]]",
    "list[str]",
]


#: The Pass-1 facts of an analyzer whose Pass 2 forks and reads nothing
#: but ``self`` and its arguments (``TreeSitterAnalyzer.forks_pass2``): an
#: empty bundle.
_NO_FACTS: tuple[()] = ()


def files_in_workers(
    items: Sequence[Any],
    work: Callable[[Any], Any],
    run: AnalysisRun,
) -> "Optional[list[Optional[tuple[Any, list[Dict[str, str]], list[str]]]]]":
    """``work`` on every item of ``items`` (one file of a pass, as the caller
    shapes it), shared among forked workers (``forked_workers``); ``None``
    when one worker is all ``worker_count`` allows.

    For analyzers that run their own loop: worker ``k`` takes every
    ``n``-th item from the ``k``-th, and sends back per item what ``work``
    returned with the failed-file records and warnings that item added to
    its copy of ``run``. One slot per item, in the order of ``items``: that
    outcome, or ``None`` where the item's worker failed, which the caller
    then runs itself (``work`` again, in this process). So the caller adds
    results, records and warnings in item order, as a serial loop would,
    whichever worker finished first. ``work`` must keep what it computes in
    what it returns (and in ``run``): what it leaves anywhere else in a
    worker is lost.
    """
    workers = worker_count(len(items))
    if workers <= 1:
        return None

    def share(k: int) -> list[tuple[int, Any]]:  # pragma: no cover - runs in a fork
        done = []
        for index in range(k, len(items), workers):
            failed_at, warned_at = len(run.failed_files), len(run.warnings)
            result = work(items[index])
            done.append((index, (result, run.failed_files[failed_at:], run.warnings[warned_at:])))
        return done

    outcomes: list[Optional[tuple[Any, list[Dict[str, str]], list[str]]]] = [None] * len(items)
    for part in fork_map(share, workers):
        for index, outcome in part or ():
            outcomes[index] = outcome
    return outcomes


def file_outcome(
    outcomes: "Optional[list[Optional[tuple[Any, list[Dict[str, str]], list[str]]]]]",
    index: int,
    item: Any,
    work: Callable[[Any], Any],
    run: AnalysisRun,
) -> Any:
    """What ``work`` gave for ``items[index]`` of :func:`files_in_workers`:
    the worker's result, with its failed-file records and warnings added to
    ``run`` here, or, where no worker ran the item, ``work(item)`` now."""
    outcome = outcomes[index] if outcomes is not None else None
    if outcome is None:
        return work(item)
    result, failed, warned = outcome
    run.failed_files.extend(failed)
    run.warnings.extend(warned)
    return result


#: What :func:`file_step` gives back: the step's result (``None`` if it
#: raised), then the failed-file records and the warnings it added.
StepOutcome = tuple[Any, list[Dict[str, str]], list[str]]


def file_step(
    run: AnalysisRun, rel_path: str, stage: str, step: Callable[[], Any],
) -> StepOutcome:
    """``step()`` for one file inside ``skipping_failed_file(run, rel_path,
    stage)``, with the failed-file records and warnings it added taken back
    out of ``run`` and returned beside its result.

    For a per-file function of :func:`files_in_workers` that runs several
    steps an analyzer's own loop ran as separate loops over the files: the
    caller adds each step's outcome (:func:`add_step`) step after step, each
    in file order, so the records come out as the separate loops left them,
    wherever the function ran."""
    failed_at, warned_at = len(run.failed_files), len(run.warnings)
    found = None
    with skipping_failed_file(run, rel_path, stage):
        found = step()
    failed, warned = run.failed_files[failed_at:], run.warnings[warned_at:]
    del run.failed_files[failed_at:], run.warnings[warned_at:]
    return found, failed, warned


def add_step(run: AnalysisRun, outcome: StepOutcome) -> Any:
    """Add a :func:`file_step` outcome's records and warnings to ``run`` and
    return its result (``None`` for a step that raised)."""
    found, failed, warned = outcome
    run.failed_files.extend(failed)
    run.warnings.extend(warned)
    return found


def _contiguous_shares(sizes: Sequence[int], shares: int) -> list[tuple[int, int]]:
    """Cut ``range(len(sizes))`` into at most ``shares`` runs of consecutive
    items of about equal total size, as ``(start, stop)`` pairs; none empty."""
    total = sum(sizes)
    cuts: list[tuple[int, int]] = []
    start, running = 0, 0
    for index, size in enumerate(sizes):
        running += size
        left = shares - len(cuts) - 1
        if left and running * shares >= total * (len(cuts) + 1) and len(sizes) - index - 1 >= left:
            cuts.append((start, index + 1))
            start = index + 1
    cuts.append((start, len(sizes)))
    return [cut for cut in cuts if cut[0] < cut[1]]


@dataclass
class FileAnalysis:
    """Intermediate analysis result for a single source file.

    Used during two-pass analysis: first pass collects symbols,
    second pass resolves cross-file references using the symbol registry.

    Attributes:
        symbols: Symbols detected in this file
        symbol_by_name: Quick lookup by symbol name for edge resolution
        import_aliases: Mapping of import alias → import path (Go, etc.)
        node_for_symbol: Mapping of symbol ID → tree-sitter node for
            automatic shape_id computation (spec §6 shape_id). Analyzers that
            populate this get shape_id computed by the base class.
    """

    symbols: list[Symbol] = field(default_factory=list)
    symbol_by_name: dict[str, Symbol] = field(default_factory=dict)
    import_aliases: dict[str, str] = field(default_factory=dict)
    node_for_symbol: dict[str, "tree_sitter.Node"] = field(default_factory=dict)
    shape_from_for_symbol: dict[str, ShapeSource] = field(default_factory=dict)
    """Symbol id → what its ``shape_id`` is computed from, where that is not
    its ``node_for_symbol`` node (:meth:`add_symbol`'s ``shape_from``)."""
    shape_keywords: frozenset[str] = frozenset()
    """Words whose text the shape step keeps (:func:`cst_structure`): set by
    an analyzer whose grammar spells control flow as plain symbols."""
    shape_keyword_heads: frozenset[str] = frozenset()
    """Node types whose first named child is a form's operator: the only
    place a keyword's text is kept (:func:`cst_structure`)."""
    shape_keyword_casefold: bool = False
    """The language's reader folds case: a head is compared lower-cased
    (:func:`cst_structure`). Set from the same flag complexity reads
    (``cyclomatic.head_text_is_case_folded``), so the two agree."""
    class_field_types: dict[str, dict[str, str]] = field(default_factory=dict)
    """Maps class/struct name → {field_name → type_name}.

    Populated by subclasses in ``extract_symbols_from_file()``.
    Aggregated by ``analyze()`` into ``_field_type_registry`` for Pass 2.
    Name-based (not Symbol-based) because the target type's Symbol
    may not exist yet during Pass 1 (it might be in another file).
    """

    interface_method_sets: dict[str, set[tuple[str, int, int]]] = field(
        default_factory=dict,
    )
    """Maps interface name → set of (method_name, param_count, return_count).

    Used for cross-file structural interface matching: a struct satisfies
    an interface if its method set (including arities) is a superset of
    the interface's.  Arity matching prevents false positives from
    coincidental method name collisions (e.g., Close() vs Close(ctx)).
    """

    struct_method_sets: dict[str, set[tuple[str, int, int]]] = field(
        default_factory=dict,
    )
    """Maps struct name → set of (method_name, param_count, return_count).

    Used alongside ``interface_method_sets`` for cross-file structural
    interface matching in Go.
    """

    dot_imports: list[str] = field(default_factory=list)
    """Package paths brought into scope unprefixed (Go ``import . "X"``).

    Powers WI-vovum / WI-mafik dot-import gap fix: a bare-identifier call
    whose name was dot-imported gets an unresolved edge keyed to the source
    package. Populated during Pass 1 by analyzers that recognize dot
    imports; consumed at call-emit time in Pass 2.
    """

    method_return_types: dict[str, str] = field(default_factory=dict)
    """Maps qualified method name → return type name.

    INV-dihos / WI-kuroj return-type registry: when a call site does
    ``x := obj.Method()`` and ``obj``'s type is known, the return type
    of ``{ObjType}.{MethodName}`` can be looked up here and assigned
    to ``x`` in var_types, enabling chained receiver-type resolution.

    Populated during Pass 1 (symbol extraction) by language analyzers
    that parse method/function signatures.  Aggregated across files
    by ``analyze()`` into ``_method_return_type_registry`` for Pass 2.

    Key format is language-specific:
    - Go: ``ReceiverType.MethodName`` (e.g. ``Engine.Query``)
    - Java: ``ClassName.methodName`` (e.g. ``Engine.query``)
    - Functions without receivers: ``FuncName`` (e.g. ``NewEngine``)
    """

    id_holders: dict[str, int] = field(default_factory=dict, repr=False)
    """Node id → start column of the symbol that holds it, for
    :meth:`add_symbol` (:func:`distinguish_same_line_id`'s table)."""

    def add_symbol(
        self, symbol: Symbol, node: Optional["tree_sitter.Node"] = None,
        shape_from: Optional[ShapeSource] = None,
    ) -> Symbol:
        """Append ``symbol`` and, when given, register its tree-sitter node.

        ``node`` is the symbol's declaration: its shape and docstring are read
        from it by the shared steps (:func:`stamp_shape_ids`). ``shape_from``,
        when the shape must come from elsewhere, is a node or a run of sibling
        nodes (a declaration the grammar splits into a signature and a body;
        an arrow function whose docstring sits on its declaration), and may be
        given without ``node``. An empty run is ignored.

        The way to add a symbol whose id another symbol of the file may
        already hold: a second declaration with one name and one kind on one
        line gets ``@<column>`` in its id's name slot
        (:func:`distinguish_same_line_id`) BEFORE ``node_for_symbol`` is keyed
        by that id. Appending to ``symbols`` and writing
        ``node_for_symbol[symbol.id]`` by hand lets the twin's node replace
        the first holder's, so the first loses its shape id and docstring.
        """
        distinguish_same_line_id(symbol, self.id_holders)
        self.symbols.append(symbol)
        if node is not None:
            self.node_for_symbol[symbol.id] = node
        if shape_from is not None and (
            not isinstance(shape_from, (list, tuple)) or len(shape_from) > 0
        ):
            self.shape_from_for_symbol[symbol.id] = shape_from
        return symbol

    def release_tree_nodes(self) -> None:
        """Drop the tree-sitter nodes Pass 1 kept for the shape and docstring steps.

        A ``Node`` keeps its whole ``Tree`` alive, and a tree takes about 23
        times its file's bytes (C++, measured), so an analysis kept for Pass 2
        with these maps filled holds every file's tree until the analyzer
        ends. Pass 2 parses each file again and reads neither map, so the
        analyze loops call this once Pass 1 is done with the file.
        """
        self.node_for_symbol = {}
        self.shape_from_for_symbol = {}


@dataclass(frozen=True)
class ArityFlags:
    """Parameter arity classification for stable_id computation (ADR-0035 §1).

    Captures the structural shape of a function's parameter list without
    recording names or types, so two functions with the same *interface
    shape* share ArityFlags. The untyped-tier stable_id
    (:func:`assemble_stable_id`) hashes these flags alongside the name,
    scope chain and decorators, so equal flags alone do not make equal ids.

    Attributes:
        param_count: Number of regular parameters (excludes self/cls/receiver).
        has_defaults: Whether any parameter has a default value.
        has_varargs: Whether variadic positional args exist (``*args``, ``...``).
        has_kwargs: Whether variadic keyword args exist (``**kwargs``).
    """

    param_count: int
    has_defaults: bool
    has_varargs: bool
    has_kwargs: bool

    def as_flags_str(self) -> str:
        """Return the canonical string form used in stable_id hashing."""
        return f"{self.has_defaults},{self.has_varargs},{self.has_kwargs}"


# ---------------------------------------------------------------------------
# Tree-sitter helper functions
# ---------------------------------------------------------------------------


def node_text(node: "tree_sitter.Node", source: bytes) -> str:
    """Extract text content for a tree-sitter node.

    Args:
        node: A tree-sitter node
        source: Source file bytes

    Returns:
        The text content of the node, decoded as UTF-8.
    """
    return source[node.start_byte:node.end_byte].decode("utf-8", errors="replace")


def node_own_text(node: "tree_sitter.Node") -> str:
    """Decoded ``node.text``, None-safe — the ONE home for this fact.

    ``tree_sitter.Node.text`` is ``bytes | None``. Every analyzer decodes it
    through this one function, so the None guard is a contract rather than
    a per-copy habit (WI-sarag, WI-vokiz). Analyzers import it under the
    local name ``_get_node_text`` (``import ... as _get_node_text``); a
    recurrence test fails if a new private copy appears.

    Distinct from :func:`node_text`, which slices the SOURCE by byte
    range — that one exists for callers that hold the file bytes and may
    face nodes from re-parsed sub-trees where ``.text`` is unavailable.
    """
    return (node.text or b"").decode("utf-8", errors="replace")


def stamp_io_mode_from_call(
    edges: list[Edge],
    first_new: int,
    call_node: "tree_sitter.Node",
    source: bytes,
    language: str,
) -> None:
    """Record a tree-sitter call's mode literal on the edges it just produced.

    THE PRODUCER SIDE OF ``io_mode``, for tree-sitter analyzers. The catalogue
    already decides which primitives a mode settles
    (:func:`~hypergumbo_core.io_boundary.mode_discriminated_primitives`) and
    where each language puts the argument
    (:func:`~hypergumbo_core.io_boundary.mode_argument_for`); this is the one
    place that reads it off a parse tree, so C and C++ cannot answer
    differently. Without it, a language with no reader of its own tags
    ``fopen(path, "w")`` as ``fs_read`` — an EXAMINED negative for the
    boundary that is true (INV-kaduh).

    Applied ONCE over ``edges[first_new:]``, keyed on the exact call node
    rather than on a line number, because two calls can share a line (see
    ADR-0038).

    A non-literal mode (``fopen(p, m)``) stamps NOTHING. Absence is recorded as
    absence: :func:`~hypergumbo_core.io_boundary.resolve_mode_boundary` applies
    the language default, and inventing ``"w"`` from ignorance would rebuild
    the false-positive population the mechanism exists to remove.
    """
    from ..io_boundary import mode_argument_for

    func_node = call_node.child_by_field_name("function")
    if func_node is None:
        return  # pragma: no cover - every grammar here names the field
    short_name = _re.split(r"::|->|\.", node_text(func_node, source))[-1]
    spec = mode_argument_for(language, short_name)
    if spec is None:
        return
    arg_list = call_node.child_by_field_name("arguments")
    if arg_list is None:
        return  # pragma: no cover - a call without an argument list
    args = [c for c in arg_list.children if c.is_named]
    if len(args) <= spec.position:
        return
    content = find_child_by_type(args[spec.position], "string_content")
    if content is None:
        # tree-sitter-javascript spells a string literal's text
        # ``string_fragment`` where C and python spell it ``string_content``
        # (WI-nolut). Read here, in the one producer, rather than in a copy.
        content = find_child_by_type(args[spec.position], "string_fragment")
    if content is None and spec.flag_modes:
        # A flag expression (Go's ``os.O_WRONLY|os.O_CREATE``). Any flag that
        # writes makes the call a write; a variable names no flag and stamps
        # nothing, exactly as a non-literal mode string does (WI-ninuz).
        stack, implied = [args[spec.position]], set()
        while stack:
            cur = stack.pop()
            stack.extend(cur.children)
            if cur.type.endswith("identifier"):
                flag_mode = spec.flag_modes.get(node_text(cur, source))
                if flag_mode is not None:
                    implied.add(flag_mode)
        if not implied:
            return
        mode = "w" if implied - {"r"} else "r"
    elif content is None:
        # Not a string literal at all — a variable, a macro, a concatenation.
        return
    else:
        mode = node_text(content, source)
    for edge in edges[first_new:]:
        if edge.meta is None:
            edge.meta = {}
        write_meta_key(edge.meta, "io_mode", mode)


def find_child_by_type(
    node: "tree_sitter.Node", type_name: str
) -> Optional["tree_sitter.Node"]:
    """Find the first child node of a given type.

    Args:
        node: Parent tree-sitter node
        type_name: The node type to search for

    Returns:
        The first matching child, or None if not found.
    """
    for child in node.children:
        if child.type == type_name:
            return child
    return None


def find_child_by_field(
    node: "tree_sitter.Node", field_name: str
) -> Optional["tree_sitter.Node"]:
    """Find a child node by field name.

    Args:
        node: Parent tree-sitter node
        field_name: The field name to look up

    Returns:
        The child at that field, or None if not found.
    """
    return node.child_by_field_name(field_name)


# ---------------------------------------------------------------------------
# ID generation helpers
# ---------------------------------------------------------------------------


# Node types that mean "a value is produced by calling something", and the
# field each grammar uses for the callee. Shared rather than re-derived per
# analyzer, because a fact recorded in N places diverges; the parity column
# (``test_constructed_from_parity``) enforces the semantics uniformly
# (WI-nopod).
_CALL_NODE_CALLEE_FIELDS: "tuple[str, ...]" = (
    "function", "constructor", "callee",
)
# Name-shaped nodes that can stand in for an unnamed callee field.
_CALLEE_NAME_NODE_TYPES: frozenset[str] = frozenset({
    "identifier", "simple_identifier", "scoped_identifier",
    "member_expression", "navigation_expression", "field_expression",
    "qualified_name", "selector_expression",
})
_CALL_NODE_TYPES: frozenset[str] = frozenset({
    "call_expression", "new_expression", "call", "constructor_invocation",
})


def constructed_from_callee(
    value_node: "Optional[tree_sitter.Node]", source: bytes,
) -> Optional[str]:
    """Render the callee of a binding's initializer, or None (WI-nopod).

    ``var app = NewC()`` -> ``"NewC"``; ``let app = pkg.Build()`` ->
    ``"pkg.Build"``. Used to stamp ``Symbol.meta["constructed_from"]`` so a
    framework YAML can key on a *construction site* — the surface used by
    every framework you configure by building an object rather than by
    decorating or subclassing one.

    Three deliberate narrowings, uniform across languages and pinned by the
    parity column:

    * only a call-valued initializer qualifies (``x = 30`` records nothing,
      or the key stops being a useful filter);
    * a constructor and a factory are treated identically, because static
      analysis cannot distinguish them and claiming otherwise would be a
      guess dressed as data;
    * a **computed** callee (``registry[k]()``) records nothing rather than a
      partial name — a YAML matching a fiction fails silently, so absence is
      the honest signal.

    Qualification is KEPT: stripping it would make ``orm.declarative_base``
    indistinguishable from a same-named local, which is unrecoverable
    downstream rather than merely inconvenient.
    """
    if value_node is None or value_node.type not in _CALL_NODE_TYPES:
        return None
    callee = None
    for field_name in _CALL_NODE_CALLEE_FIELDS:
        callee = value_node.child_by_field_name(field_name)
        if callee is not None:
            break
    if callee is None:
        # Not every grammar names the callee. Swift's `call_expression` is
        # simply `(simple_identifier, call_suffix)` with no fields at all, so
        # fall back to a leading name-shaped child. Restricted to name shapes
        # so an argument list or an operator can never be mistaken for a
        # callee — silence is the correct output for anything else.
        first = value_node.children[0] if value_node.children else None
        if first is None or first.type not in _CALLEE_NAME_NODE_TYPES:
            return None
        callee = first
    text = node_text(callee, source).strip()
    if not text:  # pragma: no cover - a callee node always spans source text;
        # the guard exists so a zero-width node from a damaged parse cannot
        # produce an empty key that a YAML regex would then match on.
        return None
    # Accept a static dotted / scoped path only. `a[k].b` and generics are
    # computed or parameterised and cannot be keyed on reliably.
    parts = text.replace("::", ".").split(".")
    if not all(part.isidentifier() for part in parts):
        return None
    return text


def make_symbol_id(
    lang: str, path: str, start_line: int, end_line: int, name: str, kind: str,
    *, column: Optional[int] = None,
) -> NodeId:
    """Generate a location-based symbol ID.

    Format: {lang}:{path}:{start}-{end}:{name}:{kind}, or with ``column``
    {lang}:{path}:{start}-{end}:{name}@{column}:{kind}

    Args:
        lang: Language identifier (e.g., "go", "rust", "python")
        path: File path
        start_line: Starting line number
        end_line: Ending line number
        name: Symbol name
        kind: Symbol kind (function, class, etc.)
        column: The node's start column (``Symbol.span.start_col``), written
            after the name as ``@<column>`` (ADR-0036 Ruling 1). Pass it
            only where the five slots would not tell two
            nodes of one file apart: a producer whose names are synthetic
            passes it always (JavaScript anonymous callbacks, ``_cb_map@16``);
            same-line twins of a declared name get it from
            :func:`distinguish_same_line_id`. The validator accepts the suffix
            only when it equals the node's start column.

    Returns:
        A location-based symbol ID.

    The ``name`` slot is sanitized ``':' -> '.'`` here — the always-on ADR-0036
    Ruling-1 chokepoint (WI-sikar). Why the name slot specifically: the
    canonical parse is anchored from the RIGHT (``span, name, kind =
    parts[-3:]``), so a colon in the name slot shifts every anchor left by one
    and the id stops parsing, while colons in the ``path`` slot are harmless and
    stay verbatim (Rust's ``std::cmp`` module ids depend on that).

    The ids it changes are those of colon-bearing source identifiers such as
    Objective-C selectors (``removeItemAtPath:error:``) and coordinate-style
    names, which unsanitized would yield unparseable seven-segment ids; a
    colon-free name passes through unchanged.

    The substitution is documented-lossy (full fidelity lives in ``Symbol.name``)
    and idempotent, so producers that route through
    :func:`sanitize_id_name_segment` themselves — the synthetic linker
    stand-ins (WI-vuzaf), the Maven manifest sites (INV-dulah) — get the same
    id. Those explicit calls are needed regardless: they pin the right *value* into
    the slot, whereas this only guarantees the slot is colon-free.
    """
    name_slot = sanitize_id_name_segment(name)
    if column is not None:
        name_slot = f"{name_slot}@{column}"
    return NodeId(f"{lang}:{path}:{start_line}-{end_line}:{name_slot}:{kind}")


def id_with_column(node_id: str, column: int) -> NodeId:
    """``node_id`` with ``@<column>`` written after its name slot.

    The slots are read from the right (the path slot may hold colons), so
    ``rust:std::cmp:3-3:max:function`` becomes ``...:max@7:function``. The
    same string :func:`make_symbol_id` builds with ``column=``.
    """
    head, name_slot, kind = node_id.rsplit(":", 2)
    return NodeId(f"{head}:{name_slot}@{column}:{kind}")


def distinguish_same_line_id(symbol: Symbol, holders: dict[str, int]) -> None:
    """Give ``symbol`` an id no symbol at ANOTHER column holds.

    ``holders`` maps each id claimed so far (in one file, or one analyzer run:
    the path is in the id) to the start column of the symbol holding it. Call
    this on every symbol as it is created, before anything reads its id:

    * the first symbol to claim an id keeps it;
    * a later symbol with that id at another start column is a different
      declaration on the same line (two Swift ``init``s, a Nix binding and
      the attribute inside it, two ``<span v-if>``): its id becomes
      :func:`id_with_column` of its own start column;
    * a later symbol at the SAME start column is the same node emitted
      twice. Its id is left alone, so ``spec_validator``'s node-id
      uniqueness check still reports it; a suffix would present one thing
      as two.

    Which twin keeps the plain id is the producer's walk order: source order
    for a tree walk. A node id is a location key and moves with any edit of
    its line, so a twin inserted ahead of another renames it like a line
    insertion would.

    The file pseudo-symbol is never suffixed (its id is the fixed triple
    ``1-1:file:file``; ``_check_one_file_node_per_path`` owns its
    duplicates), and neither is a symbol without a span: it has no column.
    """
    from .file_records import is_file_pseudo_symbol

    if symbol.span is None or is_file_pseudo_symbol(symbol):
        return
    column = symbol.span.start_col
    if holders.setdefault(symbol.id, column) == column:
        return
    symbol.id = id_with_column(symbol.id, column)
    holders.setdefault(symbol.id, column)


def distinguish_same_line_ids(symbols: Iterable[Symbol]) -> None:
    """:func:`distinguish_same_line_id` over symbols already collected.

    For a producer that builds its edges AFTER its symbol list is complete
    and reads each endpoint from the ``Symbol`` object. An id copied out
    before this runs (a dict key, an edge endpoint) is not updated.
    """
    holders: dict[str, int] = {}
    for symbol in symbols:
        distinguish_same_line_id(symbol, holders)


def make_file_id(lang: str, path: str) -> NodeId:
    """Generate an ID for a file node (used as import edge source).

    Args:
        lang: Language identifier
        path: File path

    Returns:
        A file-level symbol ID.
    """
    return NodeId(f"{lang}:{path}:1-1:file:file")


def make_module_import_dst(importer_lang: str, import_path: str) -> NodeId:
    """The canonical dst of an ``imports`` edge to a module or file by path.

    ``<importer_lang>:<import_path>:0-0:module:module`` -- the JS/TS
    analyzer's shape (the language slot is the IMPORTING file's language),
    which ``linkers/js_module`` parses to resolve the import to a file node
    and finalize materialises as a well-formed boundary node otherwise. A bare
    path as dst is no id: finalize's 4-part fallback renders it with the path
    in the language slot and ``<unknown>`` in the path slot (INV-dulah,
    WI-bufar-pokam).
    """
    return NodeId(f"{importer_lang}:{import_path}:0-0:module:module")


def make_manifest_target_dst(
    manifest_path: str, target: str, fallback_lang: str,
) -> NodeId:
    """The dst of a manifest's ``defines_target`` edge to its entry file.

    A manifest names its entry file relative to its own directory (npm
    ``bin`` / ``main`` / ``exports``, Cargo ``[[bin]] path``). The dst is
    that file's node id -- ``make_file_id`` on the path joined onto the
    manifest's directory, in the language the file's extension says (else
    *fallback_lang*: an npm bin without an extension is a node script) -- so
    the edge meets the file when it is analysed and is a well-formed id when
    it is not (a ``dist/`` build output). Callers keep the manifest-relative
    path in ``meta["target_path"]`` for the build-target linker
    (WI-bufar-pokam).
    """
    joined = posixpath.normpath(
        posixpath.join(posixpath.dirname(manifest_path), target.lstrip("./"))
    )
    lang = get_language(Path(joined)) or fallback_lang
    return make_file_id(lang, joined)


_FILE_ID_SUFFIX = ":1-1:file:file"


#: The ``limits.failed_files`` reason prefix for a file tree-sitter parsed only
#: through error recovery (WI-bulaz). A stable token, so a consumer can select
#: these without parsing prose.
PARTIAL_PARSE_REASON = "partial_parse"


def record_partial_parse(run: AnalysisRun, path: str, tree: Any) -> int:
    """Record ``path`` as partially parsed when its tree carries parse errors.

    ``tree.root_node.has_error`` is set on every tree whose parse needed error
    recovery. The grammar's recovery yields an ABSENCE (declarations inside or
    after the damaged region go missing), so without this record a file whose
    parse died looks exactly like a file that declares nothing, and the run
    still exits 0 (WI-bulaz).

    Recorded through the existing per-file channel (``limits.failed_files``),
    with a count of damaged nodes, because the file WAS analysed, just not all
    of it. Returns the count (0 for a clean tree, which records nothing; a
    recorded tree counts at least 1). Only subtrees that report an error are
    descended.

    A damaged node is an ERROR node, a MISSING node, or a node that reports
    ``has_error`` although none of its children does. The last case is real:
    tree-sitter-markdown flags pipe-table cells that way and builds no ERROR
    node at all, so counting only ERROR/MISSING nodes would report
    "0 ... node(s)" for a file just recorded as broken.
    """
    root = tree.root_node
    # The one per-file call every analyzer with its own loop makes: counts the
    # file for the heartbeat when no explicit stage does (run_status).
    count_parsed(path, root.end_byte)
    if not root.has_error:
        return 0
    count = 0
    stack = [root]
    while stack:
        node = stack.pop()
        damaged = [c for c in node.children if c.has_error or c.is_missing]
        if node.type == "ERROR" or node.is_missing or not damaged:
            count += 1
        stack.extend(damaged)
    run.record_failed_file(
        path,
        f"{PARTIAL_PARSE_REASON}: {count} damaged node(s); analysed from "
        f"tree-sitter's error recovery, so declarations in or after the damaged "
        f"region may be missing",
    )
    return count


#: The ``limits.failed_files`` reason prefix for a file whose analysis RAISED
#: and was skipped (:func:`skipping_failed_file`). A stable token, so a
#: consumer can select these without parsing prose, and tell them from the
#: :data:`PARTIAL_PARSE_REASON` records of files that were analysed.
FILE_ERROR_REASON = "analysis_error"

#: How much of an exception's message a reason keeps: a message can hold a
#: whole repr (``argument_entry`` puts the refused dict in it).
_FILE_ERROR_MESSAGE_CAP = 300


class FileFailure:
    """What :func:`skipping_failed_file` saw: ``failed`` is ``True`` once the
    body raised and the file was skipped."""

    __slots__ = ("failed",)

    def __init__(self) -> None:
        self.failed = False


def _never_contained() -> tuple[type[BaseException], ...]:
    """The exceptions a per-file guard lets through: memory exhaustion
    (``MemoryError``, :class:`MemoryPressureError` among them), which the
    next file would meet too, and a broken catalogue file
    (``CatalogueError``), which ``all_analyzers`` reports as a failed run
    rather than a crashed pass. ``KeyboardInterrupt`` and ``SystemExit`` are
    no ``Exception`` and pass anyway."""
    from ..yaml_catalogs import CatalogueError
    return (MemoryError, CatalogueError)


def record_file_error(run: AnalysisRun, path: str, step: str, exc: BaseException) -> str:
    """Record that ``path`` was skipped because ``step`` raised ``exc``.

    One ``limits.failed_files`` record (``run.record_failed_file``) whose
    reason is ``"analysis_error: <step>: <Type>: <message> at
    <module>:<line> <function>"``, the place being the innermost frame of the
    traceback (for a ``RecursionError``, the function that recursed), and
    the same line on stderr, at the moment it happens. Returns the reason.
    """
    message = str(exc)
    if len(message) > _FILE_ERROR_MESSAGE_CAP:
        message = message[:_FILE_ERROR_MESSAGE_CAP] + "..."
    frames = traceback.extract_tb(exc.__traceback__)
    where = (
        f" at {os.path.basename(frames[-1].filename)}:{frames[-1].lineno} {frames[-1].name}"
        if frames else ""
    )
    reason = f"{FILE_ERROR_REASON}: {step}: {type(exc).__name__}: {message}{where}"
    run.record_failed_file(path, reason)
    sys.stderr.write(f"[{run.pass_id}] skipped {path}: {reason}\n")
    return reason


@contextmanager
def skipping_failed_file(run: AnalysisRun, path: str, step: str) -> Iterator[FileFailure]:
    """Run the body for one file; if it raises, skip the file instead of the pass.

    The rule every loop over files follows: an exception while reading ONE
    file (a ``RecursionError`` on a pathological nesting, a ``ValueError`` a
    contract raised on a shape error recovery produced) costs that file, not
    every other file of the language. The exception is recorded
    (:func:`record_file_error`) and swallowed, and the yielded
    :class:`FileFailure` says so, so the loop can count the file as skipped
    and ``continue``. ``Exception`` is caught, ``RecursionError`` included;
    memory exhaustion and a broken catalogue are not (:func:`_never_contained`).

    The body must add the file's results to the pass's collections as its
    LAST statements, so that a file that raised adds nothing of the step:
    what it computed before raising is dropped with it.

    Before the body it calls the memory guard
    (``memory_headroom.check_memory_pressure``), whose
    ``MemoryPressureError`` stops the run rather than skipping the file.
    """
    # The memory guard between files, for every loop that skips by this
    # helper (those with a loop of their own among them): raised before the
    # body, so the file is neither analysed nor recorded as failed.
    _check_memory_pressure(run.pass_id, step, path)
    outcome = FileFailure()
    try:
        yield outcome
    except _never_contained():
        raise
    except Exception as exc:
        outcome.failed = True
        record_file_error(run, path, step, exc)


#: How many skipped files the stderr summary names before it counts the rest.
_FAILED_FILE_SUMMARY_NAMED = 5


def failed_file_summary(failed_files: Iterable[Mapping[str, Any]]) -> Optional[str]:
    """The one stderr line naming the files skipped because their analysis
    raised (:data:`FILE_ERROR_REASON` records of ``limits.failed_files``),
    or ``None`` when there are none.

    The per-file line :func:`record_file_error` writes scrolls past with the
    progress of a large run; this line comes at the end, beside the pass
    summaries, so a file that was skipped is not read as a file that was
    analysed and declares nothing."""
    failed = [f for f in failed_files if str(f.get("reason", "")).startswith(FILE_ERROR_REASON)]
    if not failed:
        return None
    named = []
    for record in failed[:_FAILED_FILE_SUMMARY_NAMED]:
        kind = str(record["reason"]).split(": ", 3)[2:3]
        named.append(f"{record.get('path')} ({record.get('analyzer', '?')}: {''.join(kind)})")
    more = len(failed) - len(named)
    return (
        f"[files] {len(failed)} file(s) skipped, in whole or in part, because "
        f"their analysis raised (limits.failed_files, reason {FILE_ERROR_REASON}): "
        + ", ".join(named) + (f", and {more} more" if more else "")
    )


def file_anchor_symbol(lang: str, path: str, pass_id: str, run_id: str) -> Symbol:
    """The symbol a call outside every function is anchored on (INV-bamij).

    Every call site an analyzer parses must emit a calls edge anchored on SOME
    symbol (INV-foluz). A call at module level, in a function literal bound to a
    module-level name, or in a static initialiser has no enclosing function, and
    would otherwise be dropped. This is the anchor of last resort: the file node
    the ``make_file_id`` id already names (the ``imports`` edges' source), which
    is how python and php anchor module-level code. One definition, so the
    analyzers that use it cannot disagree about the id, the kind or the span.
    Built for use as an edge ``src``; it is not emitted as a new symbol.
    """
    return Symbol(
        id=make_file_id(lang, path),
        name="file",
        kind="file",
        language=lang,
        path=path,
        span=Span(start_line=1, end_line=1, start_col=0, end_col=0),
        origin=pass_id,
        origin_run_id=run_id,
    )


def _read_file_end_line(repo_root: "Path", rel_path: str) -> int:
    """Line count (>=1) of ``repo_root/rel_path`` when readable, else 1.

    Shared by the two file-anchor synthesizers (the dangling-edge pass and the
    node-bearing-path pass) to stamp a real ``span.end_line`` on each synthesized
    file Symbol (INV-vaguj). The real span is load-bearing: the containment
    linker's span-based pass roots a file's top-level members at the file node by
    span containment, so a 1-1 span would leave the file an orphan. Unreadable
    files keep the schema-valid sentinel ``1`` (the INV-piroh schema gate forbids
    the negative sentinel).
    """
    try:
        file_text = (repo_root / rel_path).read_text(
            encoding="utf-8", errors="ignore",
        )
    except (OSError, ValueError):
        return 1
    line_count = file_text.count("\n")
    if file_text and not file_text.endswith("\n"):
        line_count += 1
    return line_count if line_count >= 1 else 1


def synthesize_file_symbols_for_dangling_edges(
    symbols: list[Symbol],
    edges: list[Edge],
    repo_root: "Optional[Path]" = None,
    origin_run_id: str = "",
) -> list[Symbol]:
    """Synthesize real file Symbols for any ``make_file_id``-shape dangling edge endpoint.

    Many analyzers emit import / module-level edges whose ``src`` (and
    occasionally ``dst``) is :func:`make_file_id` shape
    (``{lang}:{path}:1-1:file:file``) without emitting a matching producer-
    side ``kind="file"`` Symbol. Left dangling, ``ir.create_boundary_nodes``
    would turn every such endpoint into an external boundary node, which is
    structurally wrong: the file IS first-party (WI-ramuv).

    This helper runs at the orchestrator (after analyzer result
    aggregation, before boundary-node synthesis) and emits one real
    ``kind="file"`` Symbol per distinct dangling ``make_file_id`` id, so
    those edges land on real producer-side Symbols and never enter the
    boundary pipeline.

    Effect of ``repo_root`` (INV-vaguj)
    -----------------------------------
    When ``repo_root`` is provided, two identity claims on each synthesised
    Symbol are honest:

    * **``name``/``path``** — paths under ``repo_root`` strip to repo-relative
      form, so an analyzer that leaked an absolute path into the dangling
      endpoint id does not put a leading ``/home/.../`` prefix into
      ``Symbol.name``. The ``Symbol.path`` normalisation loop in
      ``all_analyzers`` runs later and fixes ``.path`` but never ``.name``,
      so the two would otherwise drift (INV-dihif).
    * **``span.end_line``** — when the file is readable under ``repo_root``,
      reflects the file's actual line count, not a hardcoded ``1``.
      Unreadable files retain ``end_line=1`` (a schema-valid value; a
      ``-1`` sentinel would violate the INV-piroh schema gate's
      ``minimum=0`` constraint on ``Span.end_line``).

    When ``repo_root`` is ``None`` (a call form unit tests use), paths are
    kept verbatim: ``name = path = <whatever-was-in-the-endpoint>`` and
    ``end_line = 1``.

    Args:
        symbols: All Symbols collected from analyzers (mutated only via
            return value — this function is non-destructive).
        edges: All Edges collected from analyzers.
        repo_root: Repository root. When provided, paths normalise to
            repo-relative and ``span.end_line`` reflects each file's
            actual line count.
        origin_run_id: Execution id of the ``AnalysisRun`` the orchestrator
            emits for this synthesis pass. Stamped into each
            synthesized Symbol's ``origin_run_id`` so the node->AnalysisRun
            JOIN resolves. Defaults to ``""`` for callers (unit tests) that
            don't supply a run.

    Returns:
        List of new Symbols (one per previously-dangling
        ``make_file_id`` id). The caller appends these to the global
        Symbol list.
    """
    existing_ids = {s.id for s in symbols}
    synthesized: dict[str, Symbol] = {}
    root_prefix: Optional[str] = None
    if repo_root is not None:
        root_prefix = str(repo_root).replace("\\", "/").rstrip("/") + "/"

    for edge in edges:
        for endpoint in (edge.src, edge.dst):
            if not endpoint.endswith(_FILE_ID_SUFFIX):
                continue
            if endpoint in existing_ids or endpoint in synthesized:
                continue
            # Canonical make_file_id shape is "{lang}:{path}:1-1:file:file".
            # path may itself contain colons (e.g. dart "dart:io"), so we
            # split off the language at the first colon and strip the
            # fixed suffix. Anything that doesn't match this shape was
            # filtered above.
            head = endpoint[: -len(_FILE_ID_SUFFIX)]
            colon = head.find(":")
            if colon < 0:  # pragma: no cover
                continue
            language = head[:colon]
            path = head[colon + 1 :]

            # Strip the repo_root prefix so absolute paths leaked by
            # upstream analyzers don't surface in ``name`` (INV-vaguj).
            end_line = 1
            if root_prefix is not None:
                normed = path.replace("\\", "/")
                if normed.startswith(root_prefix):
                    path = normed[len(root_prefix):]
                # Stamp the file's real line count when we can read it;
                # otherwise keep the schema-valid sentinel of 1.
                end_line = _read_file_end_line(repo_root, path)

            synthesized[endpoint] = Symbol(
                id=read_node_id(endpoint),
                name=path,
                kind="file",
                language=language,
                path=path,
                span=Span(
                    start_line=1, start_col=0,
                    end_line=end_line, end_col=0,
                ),
                origin="orchestrator_file_symbol_synthesis",
                # The orchestrator-emitted AnalysisRun's execution_id, so the
                # node->AnalysisRun JOIN resolves. '' when the
                # caller supplies no run.
                origin_run_id=origin_run_id,
            )

    return list(synthesized.values())


def synthesize_file_anchors_for_node_bearing_paths(
    symbols: list[Symbol],
    repo_root: "Optional[Path]" = None,
    origin_run_id: str = "",
) -> list[Symbol]:
    """Synthesize a ``kind="file"`` anchor for every path that has content
    nodes but no file anchor (WI-dagif).

    Sibling of :func:`synthesize_file_symbols_for_dangling_edges`: that pass is
    keyed on dangling ``make_file_id`` EDGE endpoints (WI-ramuv); this one is
    keyed on NODE-BEARING PATHS whose ``make_file_id`` has no producer-side
    ``kind="file"`` Symbol *and* no dangling edge to trigger the other pass —
    e.g. a Java/C#/Rust file with only a class + fields and no imports/calls, or
    a generated module. Without it those paths have a rootless ``contains`` tree
    (content nodes with no file root), so ``slice`` cannot expand "this file's
    symbols" and the file universe is split (WI-rajod).

    Run AFTER the dangling-edge pass so its anchors count as already-present.
    Each anchor carries a real ``span.end_line`` (the file's line count) so the
    containment linker's span-based pass roots the file's top-level members at it
    — no separate ``contains``-edge emission is needed here.

    SAFETY: these paths already carry content nodes, so they are already in the
    Additional-Files exclusion set (``content_source_paths`` in commands/survey.py) and minting their
    anchors cannot empty that surface. Nodeless files (yaml/markdown/config files
    with zero nodes) are deliberately NOT anchored here;
    :func:`synthesize_file_anchors_for_paths` mints those for the candidates the
    caller selects (WI-rajod).

    Args:
        symbols: All Symbols collected from analyzers + the dangling-edge pass.
        repo_root: Repository root; when provided, paths normalize to
            repo-relative and ``span.end_line`` reflects each file's line count.
        origin_run_id: Execution id of the orchestrator file-synthesis
            ``AnalysisRun`` (shared with the dangling-edge pass).

    Returns:
        One new ``kind="file"`` Symbol per node-bearing path that lacked one.
    """
    root_prefix: Optional[str] = None
    if repo_root is not None:
        root_prefix = str(repo_root).replace("\\", "/").rstrip("/") + "/"

    def _rel(p: str) -> str:
        if root_prefix is not None:
            normed = p.replace("\\", "/")
            if normed.startswith(root_prefix):
                return normed[len(root_prefix):]
        return p

    anchored: set[str] = {
        _rel(s.path) for s in symbols if s.kind == "file" and s.path
    }
    # path -> representative language (first content node wins; deterministic in
    # input order). host_language, because a Class-B stand-in discovered in the
    # file is content of it too: a Rails config/routes.rb holds nothing but
    # route-marker stand-ins (language None) and would otherwise get no anchor
    # (WI-mupal). A path with no host language at all is skipped — make_file_id
    # needs one.
    needs_anchor: dict[str, str] = {}
    for sym in symbols:
        language = sym.host_language
        if sym.kind == "file" or not sym.path or not language:
            continue
        rel = _rel(sym.path)
        if rel in anchored or rel in needs_anchor:
            continue
        needs_anchor[rel] = language

    synthesized: list[Symbol] = []
    for rel, language in needs_anchor.items():
        end_line = _read_file_end_line(repo_root, rel) if repo_root is not None else 1
        synthesized.append(Symbol(
            id=make_file_id(language, rel),
            name=rel,
            kind="file",
            language=language,
            path=rel,
            span=Span(start_line=1, start_col=0, end_line=end_line, end_col=0),
            origin="orchestrator_file_symbol_synthesis",
            origin_run_id=origin_run_id,
        ))
    return synthesized


def synthesize_file_anchors_for_paths(
    symbols: list[Symbol],
    path_to_language: "dict[str, str]",
    repo_root: "Optional[Path]" = None,
    origin_run_id: str = "",
) -> list[Symbol]:
    """Mint a ``kind="file"`` anchor for each ``(rel_path, language)`` whose path
    has no existing Symbol.

    Generic path-keyed minter: the caller (``all_analyzers``) selects the
    candidates via :func:`taxonomy.additional_file_candidates` + ``get_language``
    — selection lives in the caller because ``base`` cannot import the taxonomy/
    discovery/sketch modules that define the candidate filter and its exclude
    lists without a cycle. Minting (the canonical id/span/origin shape, shared
    with the dangling-edge and node-bearing synthesizers) stays here. These
    anchors are leaf nodes (their files — config/docs — carry no content nodes
    to contain), so no containment-linker rooting is needed.

    Args:
        symbols: All Symbols so far (only their ``path`` set is read, for dedup).
        path_to_language: Repo-relative path -> resolved language. Every language
            must be non-``None`` (the candidate filter requires a resolvable one).
        repo_root: Repo root; when provided, ``span.end_line`` reflects the
            file's line count.
        origin_run_id: Execution id of the shared file-synthesis ``AnalysisRun``.

    Returns:
        One new ``kind="file"`` Symbol per path that lacked one.
    """
    # Dedup against already-emitted paths, normalized to repo-relative. Some
    # analyzers (e.g. html) emit file Symbols with ABSOLUTE paths that the
    # pipeline only normalizes downstream (after this chokepoint). The candidate
    # keys here are repo-relative, so an absolute existing path would not match
    # and we would mint a duplicate file node.
    existing: set[str] = set()
    for s in symbols:
        if not s.path:
            continue
        sp = s.path
        _p = Path(sp)
        if repo_root is not None and _p.is_absolute() and _p.is_relative_to(repo_root):
            sp = str(_p.relative_to(repo_root))
        existing.add(sp)
    synthesized: list[Symbol] = []
    for rel, language in path_to_language.items():
        if rel in existing:
            continue
        end_line = _read_file_end_line(repo_root, rel) if repo_root is not None else 1
        synthesized.append(Symbol(
            id=make_file_id(language, rel),
            name=rel,
            kind="file",
            language=language,
            path=rel,
            span=Span(start_line=1, start_col=0, end_line=end_line, end_col=0),
            origin="orchestrator_file_symbol_synthesis",
            origin_run_id=origin_run_id,
        ))
    return synthesized


def run_recording_log(
    run: AnalysisRun, emit: Callable[[str], None],
) -> Callable[[str], None]:
    """A log that records each line on ``run.warnings`` before emitting it.

    The pattern for a pass's own diagnostics: a warning a consumer can read
    later from ``analysis_runs`` as well as from stderr (INV-pitab). The SCIP
    translators take a ``log`` and report what they refused through it
    (INV-sipod).
    """
    def _log(message: str) -> None:
        run.warnings.append(f"UserWarning: {message}")
        emit(message)

    return _log


def make_unresolved_edge(
    lang: str,
    src_id: NodeId,
    callee_name: str,
    line: int,
    pass_id: str,
    run_id: str,
    *,
    module_hint: str = "external",
    dst_ref: Optional[ExternalRef] = None,
    enclosing_class: Optional[str] = None,
    receiver_type_hint: Optional[str] = None,
    inherited_field_receiver: Optional[str] = None,
    call_construct: Optional[str] = None,
    qualifier: Optional[str] = None,
    super_receiver: bool = False,
    stdlib_member_name: bool = False,
    awaits_backend: bool = False,
    instantiates: bool = False,
    argument_count: Optional[int] = None,
    candidates: Optional[Iterable[str]] = None,
    receiver_origin: Optional[Mapping[str, Any]] = None,
    arguments: Optional[Sequence[Mapping[str, Any]]] = None,
    type_argument_count: Optional[int] = None,
) -> Edge:
    """Create an unresolved-external call edge for a callee not in the project.

    All language analyzers use this when a function/method call cannot be
    resolved to a project symbol.  The resulting edge has confidence 0.50
    and a standardized dst ID format:  {lang}:{module_hint}:0-0:{name}:unresolved,
    minted by :func:`make_symbol_id` (``:`` in the name folds to ``.``; an
    empty ``module_hint`` is ``external``).

    Args:
        lang: Language identifier (e.g., "c", "java", "rust")
        src_id: Symbol ID of the caller
        callee_name: Name of the called function/method
        line: Source line number of the call
        pass_id: Analyzer pass ID
        run_id: Execution run ID
        module_hint: Module/package context when known (default "external").
        dst_ref: Optional structured ``ExternalRef`` (WI-tihup). When a
            caller supplies a richer ref it wins; otherwise one is derived
            from ``(lang, module_hint, callee_name)`` (ADR-0037 ruling 2),
            EXCEPT when ``module_hint`` is the ``"external"`` sentinel — then
            the module is unknown and ``dst_ref`` stays ``None`` (WI-huzuv,
            the ADR-0037 "unidentified reference" cell). The ``dst``
            string is built from the same components so the two stay coherent.
        enclosing_class: Owning class short name of the call site (Site 1:
            bare / `this` / `self` calls). Lands on ``Edge.meta`` under
            ``"enclosing_class"`` for the inherited_calls linker to walk the
            ancestor chain (INV-nilud).
        receiver_type_hint: Inferred receiver type short name (Site 2:
            typed-receiver calls). Lands on ``Edge.meta`` under
            ``"receiver_type_hint"``.
        inherited_field_receiver: Receiver identifier when believed to be
            an inherited field (Site 3). Lands on ``Edge.meta`` under
            ``"inherited_field_receiver"``.
        call_construct: Syntactic form of the call site — ``"method"`` for a
            call on a receiver. Lands on ``Edge.meta`` under
            ``"call_construct"``, where BOTH taint gates read it:
            ``io_boundary.gate_named_entry`` (an untyped method call never
            matches a catalogued entry) and ``_register_sanitizer_callers``
            (an untyped method call never registers a barrier). Declaring it
            is what stops a name-shortening improvement — putting a real
            receiver type in ``module_hint`` also shortens ``w.doFinal`` to
            ``doFinal`` — from turning into a PHANTOM BARRIER, since the
            sanitizer path matches on the short name and never reads
            ``module_hint``. Omit it only when the call genuinely has no
            receiver. Must be a value declared in
            :mod:`hypergumbo_core.call_constructs`; any other raises
            ``ValueError``.
        qualifier: The owner the call site NAMES, as written
            (``Util`` in ``Util.Helper()``, ``Ns.Util`` in
            ``Ns.Util.Helper()``): a type or namespace path, not a variable.
            Lands on ``Edge.meta`` under ``"qualifier"``. The shared pass
            decides which declaration that name means from the caller's file
            (its import table) and looks the callee up there (ADR-0064); it
            is read only for files that hand over a table.
        super_receiver: The call is written on the parent (``super.m()``,
            ``base.M()``, ``super().m()``): pass it with ``enclosing_class``.
            Lands on ``Edge.meta`` under ``"super_receiver"`` (only when
            true). The inherited-calls linker then starts its walk at the
            enclosing type's PARENTS: the enclosing type's own method of
            that name, which is the usual caller, is never the callee.
        stdlib_member_name: The callee's name is one the language's own
            standard library defines on its types (JavaScript ``push``,
            ``then``, ``forEach``), so a receiver of unknown type may well
            be the library's. Lands on ``Edge.meta`` under
            ``"stdlib_member_name"`` (only when true). The single-holder
            name linker then does not bind the call to the repository's one
            declaration of that name: the library is a second holder.
        awaits_backend: The producer has nothing to say about this call but
            where it is written (a generic name on a receiver of no known
            type), and wrote the stub ONLY so that a type backend's index
            can name the callee at that token (ADR-0057 section 15.8).
            Lands on ``Edge.meta`` under ``"awaits_backend"`` (only when
            true). The merge pass removes the fact from a stub it names,
            and :func:`hypergumbo_core.analyze.merge_producers
            .drop_stubs_no_backend_named` removes every stub that still
            carries it, so a run with no backend holds none.
        argument_count: How many arguments the call site writes (a trailing
            lambda is one), or ``None`` when the site does not say (a spread,
            an analyzer that does not count). Lands on ``Edge.meta`` under
            ``"argument_count"``. The shared call resolution leaves out the
            overloads of the callee's name that cannot take that many
            (``overload_arity``; ADR-0064).
        instantiates: The site constructs a type (``new Conn()``): the stub
            is an unresolved ``instantiates`` edge (evidence ``ast_new``)
            whose callee is the TYPE as written. The inherited-calls linker
            binds it to the type that name means from the caller's file,
            through the file's import table (ADR-0064); with no table it
            stays as it is.
        candidates: The node ids of the declarations the caller's own lookup
            refused to choose among (``tie_candidates``). Lands on
            ``Edge.meta`` under ``"candidates"``, sorted and capped
            (:mod:`hypergumbo_core.candidates`); fewer than two writes
            nothing.
        receiver_origin: Where a receiver the analyzer could not type came
            from (:mod:`hypergumbo_core.receiver_origin`: built by
            ``call_origin`` or ``builtin_value_origin``). Lands on
            ``Edge.meta`` under ``"receiver_origin"``, a copy, ONLY when
            none of ``receiver_type_hint``, ``qualifier``, ``super_receiver``
            and ``inherited_field_receiver`` is given: those say what the
            receiver is, and an origin beside them would be a second answer
            (audit 0031, pair 7). A value the module does not read as an
            origin raises ``ValueError``.
        arguments: What the call's own code states about each argument it
            writes, in order (:mod:`hypergumbo_core.arguments`: entries
            built by ``argument_entry``). Lands on ``Edge.meta`` under
            ``"arguments"``, a copy. Given only with ``argument_count``,
            and as many entries as that count: a list of another length,
            or one the module does not read, raises ``ValueError``.
        type_argument_count: How many explicit type arguments the call
            writes (C# ``Handle<TException>()`` 1, ``Handle()`` 0). Lands on
            ``Edge.meta`` under ``"type_argument_count"``; the shared
            resolution keeps the overloads that declare that many type
            parameters (``overload_arity.by_type_arguments``).
    """
    # Both slots through the factory (ADR-0036 Ruling 1): the name slot folds
    # ':' to '.', so a selector, a Rust/C++ path or a PowerShell argument such
    # as ``custom-columns=:.metadata.name`` cannot shift the right-anchored
    # slots (the lossless name is ``meta["callee_name"]``, below); and an
    # empty module hint is the "external" sentinel, never an empty path slot
    # (WI-zolat). Finalize keys the boundary node on (lang, path, lossless
    # name) either way, so the folded spelling moves no boundary id.
    module_hint = module_hint or "external"
    dst_id = make_symbol_id(lang, module_hint, 0, 0, callee_name, "unresolved")
    # ADR-0037 ruling 2: derive dst_ref from the components this helper already holds,
    # so producers need not remember to pass it (WI-zuhon). A caller-supplied richer ref
    # still wins. EXCEPTION (WI-huzuv): when module_hint is the "external" sentinel the
    # module is unknown, so dst_ref stays None — the "unidentified reference" cell of the
    # ADR-0037 table (False, None); promoting the literal sentinel to a path would invent
    # false precision. The finalize edge-resolution sub-step backstops bypassing producers.
    if dst_ref is None and module_hint != "external":
        dst_ref = ExternalRef(lang=lang, module_path=module_hint, name=callee_name)
    # ADR-0036 Ruling 1: THE LOSSLESS HOME FOR THE NAME, and it is not the id.
    # The id's name slot is deliberately lossy ("names containing ``:`` are
    # sanitized ``:`` -> ``.`` ... the ID is a location-addressed key, not a
    # fidelity surface"), and the same ruling instructs consumers needing the
    # exact name to read it from elsewhere and NEVER re-derive it from the id.
    # ``meta["callee_name"]`` is that elsewhere. An Objective-C selector ENDS in
    # a colon, so the id's second-to-last token is the EMPTY STRING and a
    # boundary node synthesised from the id alone would get ``name=''``, losing
    # ``writeToFile:atomically:`` entirely (INV-divuf, WI-nakut). Stamped
    # UNCONDITIONALLY -- including the WI-huzuv cell
    # above where ``dst_ref`` is correctly withheld because the module is
    # unknown, which is precisely the objc cell. Carrying the name in
    # ``dst_ref`` sometimes and here otherwise would give one fact two homes
    # and leave every consumer asking which cell it is in first.
    hint_meta: Dict[str, Any] = {"callee_name": callee_name}
    if enclosing_class is not None:
        hint_meta["enclosing_class"] = enclosing_class
    if receiver_type_hint is not None:
        hint_meta["receiver_type_hint"] = receiver_type_hint
    if inherited_field_receiver is not None:
        hint_meta["inherited_field_receiver"] = inherited_field_receiver
    if call_construct is not None:
        # The declared vocabulary (WI-dapap): a value computed at run time is
        # checked here, where the static emit scan cannot see it.
        hint_meta["call_construct"] = _require_declared_construct(call_construct)
    if qualifier is not None:
        hint_meta["qualifier"] = qualifier
    if super_receiver:
        hint_meta["super_receiver"] = True
    if stdlib_member_name:
        hint_meta["stdlib_member_name"] = True
    if awaits_backend:
        hint_meta["awaits_backend"] = True
    if argument_count is not None:
        hint_meta["argument_count"] = argument_count
    tied, cut = _listed_candidates(candidates)
    if tied:
        hint_meta["candidates"] = tied
        if cut:
            hint_meta["candidates_cut"] = cut
    if receiver_origin is not None and not (
        receiver_type_hint is not None or qualifier is not None or super_receiver
        or inherited_field_receiver is not None
    ):
        if not _origin_well_formed(receiver_origin):
            raise ValueError(
                f"receiver_origin={receiver_origin!r} is not an origin "
                "hypergumbo_core.receiver_origin reads; build it with "
                "call_origin or builtin_value_origin"
            )
        hint_meta["receiver_origin"] = copy.deepcopy(dict(receiver_origin))
    if arguments is not None:
        written = [dict(entry) for entry in arguments]
        if not _arguments_well_formed(written) or len(written) != argument_count:
            raise ValueError(
                f"arguments={written!r} with argument_count={argument_count!r} is "
                "not an argument list hypergumbo_core.arguments reads: one "
                "argument_entry per argument the call writes, the count known"
            )
        hint_meta["arguments"] = copy.deepcopy(written)
    if type_argument_count is not None:
        hint_meta["type_argument_count"] = type_argument_count
    return Edge.create(
        src=src_id,
        dst=dst_id,
        edge_type="instantiates" if instantiates else "calls",
        line=line,
        origin=pass_id,
        origin_run_id=run_id,
        evidence_type="ast_new" if instantiates else "ast_call_direct",
        is_resolved=False,
        dst_ref=dst_ref,
        meta=hint_meta or None,
    )


def claim_declaration_silence(
    run: AnalysisRun, declared: Sized, symbols: Sized, edges: Sized,
) -> None:
    """An analyzer that read files and emits nothing says why (WI-lisan).

    An analyzer's scan finds declarations, and its emission is those
    declarations, so a silent run either declared nothing
    (``no_candidate_construct``) or declared something that post-processing
    then dropped (``candidates_unresolved``). ``declared`` is the scan's
    finding -- for the base pipeline, pass 1's symbols before
    ``post_process``. Call it after ``run.files_analyzed`` is set: a run that
    read no file is the orchestrator's ``no_candidate_files``, and a run that
    emitted something has no silence to explain.
    """
    if run.files_analyzed and not symbols and not edges:
        run.silence_reason = silence_reason_for_candidates(declared)


def defer_bare_method_call(
    candidate_kind: str,
    candidate_name: str,
    match_type: str,
    enclosing_type: Optional[str],
    separator: str = ".",
) -> bool:
    """Should a BARE call that resolved to ``candidate`` be WITHHELD? (INV-fahub)

    A bare / implicit-``this`` / ``self`` call (``copy(...)``, a chained-receiver
    call whose receiver token was dropped, a same-file short-name hit) may
    legitimately reach a free function / object, or a method of its OWN enclosing
    class (implicit ``this``). It must NOT confidently bind to a DIFFERENT class's
    method on weak short-name evidence — that is the cross-language magnet misbind
    (``copy`` → ``FileCopyTask.copy``, ``delete`` → ``ActivityPubClient.delete``:
    every such call site → one arbitrary def). Deferring
    such a call to the shared ``inherited_calls`` **Site-1** walker (by emitting
    ``make_unresolved_edge(..., enclosing_class=<enclosing_type>)``) lets it be
    recovered iff the method is actually on the enclosing class's linearization (a
    genuine *inherited* implicit-``this`` call), and left honestly external when it
    is a cross-class magnet — INV-nogof (withhold, never pick-first) + INV-nilud
    (the linker owns resolution).

    Returns ``True`` to DEFER, ``False`` to bind directly. ``match_type`` is the
    resolver's ``LookupResult.match_type``; pass ``"suffix"`` for a bare same-file
    ``local_symbols`` hit (an exact *short-name* match, but still weak evidence for
    a cross-class target). Owner class is parsed from ``candidate_name``'s
    ``"Owner<sep>method"`` shape; ``separator`` defaults to ``"."`` (Scala / Swift /
    Go / most) but callers whose method names use another separator pass it — e.g.
    Rust / C++ (``"Owner::method"``) pass ``separator="::"``. A name with no
    separator (a free def) never defers.
    """
    if candidate_kind != "method":
        return False
    if _is_method_of(candidate_name, enclosing_type, separator):
        return False  # same-class implicit ``this``/``self`` — bind directly
    # Cross-class (or owner-unknown) method: only a strong exact / import-scoped
    # match is trustworthy for a bare call; a weak suffix / ambiguous / same-file
    # short-name collision is the magnet — defer to Site-1.
    return match_type not in ("exact", "path_hint")


def _is_method_of(
    candidate_name: str, enclosing_type: Optional[str], separator: str,
) -> bool:
    """Whether ``candidate_name`` is ``"<enclosing_type><sep><method>"``."""
    if enclosing_type is None or separator not in candidate_name:
        return False
    return candidate_name.rsplit(separator, 1)[0] == enclosing_type


def resolved_by_for_bare_call(
    candidate_kind: str,
    candidate_name: str,
    lookup_resolved_by: str,
    enclosing_type: Optional[str],
    separator: str = ".",
) -> str:
    """The ``resolved_by`` value of a bare call bound to ``candidate``.

    The companion of :func:`defer_bare_method_call`, for the sites that bind
    instead of deferring: a bare call to a method of the caller's own
    enclosing type is ``own_type`` (the language's implicit-receiver rule,
    the same test that makes ``defer_bare_method_call`` bind it), whatever
    lookup produced the candidate. Anything else keeps ``lookup_resolved_by``,
    the value the lookup itself gives (``LookupResult.resolved_by``, or
    ``same_file`` for a hit in the file's own table).

    ONLY FOR A BARE CALL, or one whose receiver is ``self`` / ``this``. Several
    analyzers send ``obj.m()`` on an untyped receiver down the same lookup
    path and bind it when ``m`` is a method of the enclosing type; nothing
    says ``obj`` is the enclosing object, so such a site passes the lookup's
    own value and does not call this.
    """
    if candidate_kind == "method" and _is_method_of(
        candidate_name, enclosing_type, separator,
    ):
        return _OWN_TYPE
    return lookup_resolved_by



def refused_tie(lookup_result: Any) -> bool:
    """Did the lookup refuse to choose among declarations of the repository?

    True when it found no symbol and kept two or more candidates: a name
    several declarations hold, with no import or own-file evidence for one
    (``symbol_resolution``; WI-gizon). The call is IN the repository, only its
    target is undecided, so an analyzer emits it as an unresolved edge
    (``make_unresolved_edge``) rather than dropping it as it drops a name
    nothing declares: a dropped call reads as no call to every consumer (the
    dead-code walk among them), an unresolved one does not.
    """
    if getattr(lookup_result, "found", True):
        return False
    return len(getattr(lookup_result, "candidates", None) or []) >= 2


def tie_candidates(lookup_result: Any) -> list[str]:
    """The node ids a refused tie was among (``refused_tie``), for
    ``make_unresolved_edge(candidates=...)``; empty when the lookup was no
    refused tie. A candidate with no id is left out."""
    if not refused_tie(lookup_result):
        return []
    return [
        candidate_id
        for candidate in getattr(lookup_result, "candidates", None) or []
        if (candidate_id := getattr(candidate, "id", None))
    ]


def defer_unresolved_tie(lookup_result: Any) -> bool:
    """Should an UNRESOLVED tie be deferred to Site-1? (INV-fahub, WI-jomik)

    The shared resolvers do not pick among two or more candidates without
    in-file evidence (``symbol_resolution`` module docstring): such a lookup
    returns no symbol, its candidates kept. :func:`defer_bare_method_call`
    defers a weak hit on a method by stamping ``enclosing_class`` so the
    ``inherited_calls`` Site-1 walker can recover a genuine own-class or
    inherited implicit-``this`` call. A tie among methods is the same call
    without a pick, so it is deferred the same way: True when the lookup found nothing and at least two of its
    candidates exist, one of them a method. Callers OR this into their
    ``_defer`` and emit the unresolved edge with ``enclosing_class``.
    """
    if getattr(lookup_result, "found", True):
        return False
    candidates = getattr(lookup_result, "candidates", None) or []
    return len(candidates) >= 2 and any(
        getattr(c, "kind", None) == "method" for c in candidates
    )

def make_route_stable_id(method: str, path: str) -> StableId:
    """Compute a collision-free stable_id for route symbols.

    Uses ``_short_sha256("route:{method}:{path}")`` per ADR-0035 §3
    (INV-hunup). Hashing the path with the method keeps same-method routes
    from colliding, and the output has the canonical ``hgstableid<N>:<16hex>``
    shape the other ``make_*_stable_id`` factories use. The result is
    file-blind; :func:`widen_route_stable_ids` folds in the declaring file
    later.

    Args:
        method: HTTP method (e.g. "GET", "POST", "ANY"). Case-insensitive —
            the value is upper-cased internally for consistency.
        path: Route path (e.g. "/users", "/posts/:id").

    Returns:
        A ``hgstableid<N>:<16hex>``-shaped string that uniquely identifies the
        (method, path) pair.
    """
    # Normalize empty paths to "/" — empty strings from annotation extraction
    # (e.g., @GetMapping("") or sub-resource locators without @Path) should
    # hash identically to the root path (INV-nimik).
    normalized = path if path else "/"
    return _short_sha256(f"route:{method.upper()}:{normalized}")


def make_route_symbol(
    *,
    language: str,
    path: str,
    span: Span,
    method: str,
    route_path: str,
    origin: str,
    origin_run_id: str,
    framework_role: str = "route",
    handler_ref: Optional[str] = None,
    extra_meta: Optional[dict[str, Any]] = None,
    is_exported: bool = False,
    protocol_origin: Optional[str] = None,
    discovery_language: Optional[str] = None,
) -> Symbol:
    """Mint a route-marker Symbol with canonical identity + provenance (WI-zugob).

    The shared minting chokepoint for route markers. A hand-rolled marker
    drifts in three ways the validators catch — an id kind-slot of the literal
    ``route`` (``route`` is not a registered symbol kind, so ``id_format``
    fails), an absent ``origin_run_id`` (``cross_field``), and an unregistered
    ``origin`` pass-id (``axis_conformance``).
    ``framework_patterns.materialize_route_symbols`` mints through it too
    (WI-tufil).

    **Naming.** ``Symbol.name`` is ``"{METHOD} {path}"`` and the id name-slot is
    derived from it, so ADR-0036 Ruling 1 (``id name-slot == sanitized(name)``)
    holds by construction. The handler's own name is NOT the record name — it
    lives in ``meta['handler_ref']``, which is what ``linkers/route_handler``
    already resolves against. That direction is forced, not stylistic: a
    multi-method registration (Starlette ``methods=['GET','POST']``, a Django
    class-based view expanded per verb) emits several markers at the SAME span,
    so a handler-derived name-slot would collide their ids, while the
    method+path pair is unique by construction.

    Args:
        language: Producer language for the id lang-slot.
        path: File path the registration appears in.
        span: Registration span (the marker is anchored at the call site).
        method: HTTP verb, or a transport sentinel (``WS``/``LIVE``/``RPC``) —
            split out of the verb field by :func:`routes.transport_meta`.
        route_path: Route path; empty normalizes to ``"/"`` (INV-nimik).
        origin: Producing pass-id — MUST be registered (axis_conformance).
        origin_run_id: ``execution_id`` of the producing AnalysisRun — MUST be
            non-empty and join a real run (cross_field).
        framework_role: ``route`` (default), ``route_mount`` or ``route_include``.
        handler_ref: Handler name, preserved in meta for the route_handler
            linker. Producers whose linker branch keys on a different meta key
            (go reads ``handler_name``) pass theirs via ``extra_meta`` instead.
        extra_meta: Producer-specific meta merged last (e.g. ``view_name``,
            ``wrapper_name``). Callers should NOT re-supply ``route_path`` /
            ``http_method`` / ``framework_role`` here — the factory owns those,
            and re-supplying ``http_method`` would undo the transport split.
        is_exported: Whether the route's handler is part of the public API
            (go derives it from the handler's leading capital).
        protocol_origin: ADR-0031 Class B family. EVERY route marker is a
            synthetic stand-in for the ROUTE, not a declaration (WI-mupal):
            the marker is named for the route, anchored
            at the registration, and reaches the handler -- itself a separate
            node -- by a ``dispatches_to`` edge; ADR-0035 types the route as a
            LOGICAL entity. So ``Symbol.language`` is always ``None``. Left
            ``None`` here, the family is the route's transport
            (:func:`routes.route_protocol_origin`: ``http``, ``websocket``,
            ``phoenix_ipc``, ``grpc``). A linker that fabricates a marker from a
            protocol definition passes its own (``grpc``, ``annotation``). The id
            lang-slot uses ``language`` either way, so the id stays a parseable
            five-segment ADR-0036 record.
        discovery_language: Host source language of the marker. Left ``None``
            with ``protocol_origin`` also ``None`` (every analyzer and the route
            materializer), it is ``language``: the analyzer found the
            registration in a file of that language. A linker passing its own
            ``protocol_origin`` states this EXPLICITLY, because the two are not
            always the same judgement: the grpc linker deliberately leaves it
            ``None`` (a gRPC route is fabricated from a service definition, not
            discovered inside a host file), while the annotation linker sets it
            to the language of the file carrying the directive.

    Returns:
        A route-marker ``Symbol`` with ``kind="function"`` (``route`` is not a
        symbol kind: ADR-0027 folds it into ``function``, as for every Class-B
        stand-in; the route
        signal lives in ``meta.framework_role``).
    """
    from ..routes import route_protocol_origin, transport_meta

    if protocol_origin is None:
        protocol_origin = route_protocol_origin(method)
        discovery_language = language

    normalized_path = route_path if route_path else "/"
    name = f"{method} {normalized_path}"
    meta: dict[str, Any] = {
        "route_path": normalized_path,
        **transport_meta(method),
        "framework_role": framework_role,
    }
    if handler_ref:
        meta["handler_ref"] = handler_ref
    if extra_meta:
        meta.update(extra_meta)
    return Symbol(
        id=make_symbol_id(
            language, path, span.start_line, span.end_line,
            sanitize_id_name_segment(name), "function",
        ),
        name=name,
        kind="function",
        # ADR-0031 Class B: a synthetic stand-in has no source language of
        # its own; where it was DISCOVERED is discovery_language.
        language=None,
        discovery_language=discovery_language,
        protocol_origin=protocol_origin,
        path=path,
        span=span,
        origin=origin,
        origin_run_id=origin_run_id,
        stable_id=make_route_stable_id(method, normalized_path),
        meta=meta,
        line_span=span.end_line - span.start_line + 1,
        is_exported=is_exported,
    )


def make_site_stable_id(protocol_origin: str, rel_path: str, target: str) -> StableId:
    """ADR-0035 §3 SITE-axis identity for ``call_site`` stand-ins (WI-napoh).

    Identity formula: ``sha256("site:{protocol_origin}:{rel_path}:{target}")[:16]``.

    SITE-axis kinds represent a CODE LOCATION — "this file issues this call" — so
    their identity MUST fold the declaring file's repo-relative path (``rel_path``),
    unlike LOGICAL kinds (message_queue / event_sourcing topics, routes) whose
    identity is the external target deduped across reference sites. A LOGICAL,
    file-blind factory (:func:`make_route_stable_id`,
    :func:`make_protocol_stable_id`) would make two files issuing ``GET
    /api/users`` (or running ``SELECT users``) collide cross-file (INV-tazaj,
    WI-napoh). The dedicated ``site:`` namespace also guarantees a SITE id can
    never collide with a LOGICAL id by construction.

    ``target`` is the per-family logical target string (e.g. ``"GET:/api/users"``
    for http, ``"SELECT:users"`` for sql). The within-file occurrence ordinal is
    NOT folded here — :func:`split_within_file_stable_id_collisions` adds the
    ``:occ:<n>`` suffix downstream, completing the §3 ``(path, target, occurrence)``
    SITE key (line numbers stay OUT of the hash, §3).
    """
    return _short_sha256(f"site:{protocol_origin}:{rel_path}:{target}")


def make_entry_stable_id(entry_type: str, name: str, path: str) -> StableId:
    """Compute a collision-free stable_id for entry-point symbols.

    Uses ``_short_sha256("entry:{entry_type}:{name}:{path}")`` per ADR-0035
    §3 (INV-hunup). Used for symbols like WGSL shader stages (@vertex,
    @fragment, @compute); hashing the name with the entry type keeps
    same-type entry points from colliding. The output has the canonical
    ``hgstableid<N>:<16hex>`` shape, so consumers can match it against the
    ``_check_stable_id_format`` regex without a special case.

    ADR-0035 §4: the declaring file ``path`` is folded in. Shader entry names are file-scoped
    (every shader has a ``main``), so without the path two ``@vertex fn main`` in distinct files
    collapse to one stable_id.

    Args:
        entry_type: Entry point category (e.g. "vertex", "fragment", "compute").
        name: Symbol name (e.g. the function name).
        path: Repo-relative path of the declaring file.

    Returns:
        A ``hgstableid<N>:<16hex>``-shaped string that uniquely identifies the
        (entry_type, name, path) triple.
    """
    return _short_sha256(f"entry:{entry_type}:{name}:{path}")


def _digest16(payload: str) -> str:
    """The first 16 hex digits of ``sha256(payload)``: the digest every
    stable id and shape id carries after its label."""
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def _short_sha256(payload: str) -> StableId:
    """Return the ``hgstableid<N>:{16-hex}`` stable id of a hash input.

    The ONE place a tree-sitter (or Python ``ast``) stable id is minted (the
    ``StableId`` wrap; see ``hypergumbo_core.ir.StableId``): every
    ``make_*_stable_id`` factory and ``assemble_stable_id`` reach it. The
    label is ``identity_schemes.STABLE_ID_PREFIX``, derived from the scheme constant
    (ADR-0035 §"Value labels"); the digest is ``sha256(payload)[:16]``.
    The SCIP arm mints through :func:`mint_scip_stable_id` instead.
    """
    return StableId(STABLE_ID_PREFIX + _digest16(payload))


def mint_scip_stable_id(payload: str) -> StableId:
    """Return the ``hgscipid<N>:{16-hex}`` stable id of a SCIP hash input.

    The ONE place a rust-analyzer (SCIP) arm stable id is minted:
    ``scip.index.scip_stable_id`` and the occurrence re-mint of a SCIP id
    (:func:`split_within_file_stable_id_collisions`) reach it. A separate
    mint because the SCIP arm hashes a different input (document path and
    moniker) from the tree-sitter factories, and one label over two
    algorithms would hide which one a value came from (ADR-0035 §"Value
    labels"). Lives here, not in ``scip``, because the occurrence re-mint
    needs it and ``scip`` imports this module.
    """
    return StableId(SCIP_STABLE_ID_PREFIX + _digest16(payload))


def mint_shape_id(structure: str) -> ShapeId:
    """Return the ``hgshapeid<N>:{16-hex}`` shape id of a structural skeleton.

    The ONE place a ``Symbol.shape_id`` is minted (the ``ShapeId`` wrap):
    the tree-sitter walker (:func:`compute_shape_id`)
    and Python's ``ast``-based ``_compute_shape_id`` /
    ``_compute_value_shape_id`` each build their skeleton string and hash
    it here, so the hash, its truncation and its label live once.
    """
    return ShapeId(SHAPE_ID_PREFIX + _digest16(structure))


#: Node types the tree-sitter shape walker never emits (and never descends).
SHAPE_SKIP_TYPES: frozenset[str] = frozenset(
    {"comment", "line_comment", "block_comment", "ERROR", "MISSING"}
)

#: What a shape is computed from: one syntax node, or a run of sibling nodes
#: that together make one declaration (a grammar that gives a function's
#: signature and body as siblings, as Dart's does: WI-gifak decision D8).
ShapeSource = Union["tree_sitter.Node", Sequence["tree_sitter.Node"]]


def cst_structure(
    node: "tree_sitter.Node", keywords: AbstractSet[str] = frozenset(),
    heads: AbstractSet[str] = frozenset(), casefold: bool = False,
) -> str:
    """Build an S-expression skeleton of a CST subtree.

    Uses an explicit stack to avoid RecursionError on deeply nested code
    (same rationale as ``iter_tree()``).  The output is a parenthesised
    S-expression where only *named* structural nodes contribute, with
    leaf nodes (identifiers, literals, keywords) represented by their
    type name alone.

    Example output for ``def foo(x): return x + 1``::

        (function_definition identifier (parameters identifier)
         (block (return_statement (binary_operator identifier integer))))

    ``keywords``: words whose TEXT is part of the structure. In a grammar
    that spells control flow as ordinary symbols (a Lisp's ``(if ...)``, an
    Elixir ``if`` macro call), ``if`` and ``max`` are both a ``symbol``, and
    ``(if (> x 1) 1 2)`` would share a shape with ``(max (> x 1) 1 2)``.
    ``heads``: the node types whose FIRST named child is the operator of the
    form (a Lisp list, an Elixir call, a Wolfram call). A node whose text is
    a keyword is emitted as ``type=text``, and not descended, only in that
    head position: a parameter or a local spelled ``case`` is an ordinary
    name and keeps the skeleton name-free. Keywords without heads are
    refused (``ValueError``). A form whose head position holds something
    that is not the operator (a Common Lisp lambda list ``(case x)``) is
    read as if it were: the cost is a shape that tells such a list apart by
    its first parameter's name. Only nodes no longer than the longest
    keyword are read, so an analyzer that names none pays nothing and gets
    the same skeleton as before.
    ``casefold``: the language's reader folds case (Common Lisp), so a head is
    compared lower-cased and emitted so: ``IF``, ``If`` and ``if`` are one
    word, and ``keywords`` is given in lower case.
    """
    if keywords and not heads:
        raise ValueError("cst_structure: keywords need the head node types")
    parts: list[str] = []
    skip = SHAPE_SKIP_TYPES
    longest = max((len(k) for k in keywords), default=0)
    # Stack entries: (node | None, phase, in head position)
    #   phase 0 → process / open the node
    #   phase 1 → close the node (append ")")
    stack: list[tuple["tree_sitter.Node | None", int, bool]] = [(node, 0, False)]

    while stack:
        current, phase, is_head = stack.pop()

        if phase == 1:
            parts.append(")")
            continue

        assert current is not None  # pragma: no cover - type narrowing

        # Skip anonymous nodes (punctuation) and filtered types
        if not current.is_named or current.type in skip:
            continue

        if is_head and current.end_byte - current.start_byte <= longest:
            text = (current.text or b"").decode("utf-8", "replace")
            if casefold:
                text = text.lower()
            if text in keywords:
                parts.append(f"{current.type}={text}")
                continue

        # Collect named, non-skip children
        named_children = [
            c for c in current.children
            if c.is_named and c.type not in skip
        ]

        if not named_children:
            # Leaf: just emit the type name (covers identifiers, literals, etc.)
            parts.append(current.type)
        else:
            # Non-leaf: open S-expression, push closing marker + children
            parts.append(f"({current.type}")
            stack.append((None, 1, False))
            opens_form = longest > 0 and current.type in heads
            for i in range(len(named_children) - 1, -1, -1):
                stack.append((named_children[i], 0, opens_form and i == 0))

    return " ".join(parts)


def compute_shape_id(
    source: ShapeSource, keywords: AbstractSet[str] = frozenset(),
    heads: AbstractSet[str] = frozenset(), casefold: bool = False,
) -> ShapeId:
    """The tree-sitter ``shape_id`` of one node, or of a run of sibling nodes.

    THE one tree-sitter shape walker (spec §6 shape_id): every analyzer that
    has a tree-sitter node for a symbol reaches it, through
    :func:`stamp_shape_ids` or :meth:`TreeSitterAnalyzer.compute_shape_id`.
    A run hashes its members' skeletons in order, joined as one, so a run of
    one node has the same value as the node alone. An empty run is refused
    (``ValueError``): it would hash the empty skeleton, one shape every such
    symbol would share. ``keywords``, ``heads`` and ``casefold``: see :func:`cst_structure`.

    Walks the tree-sitter concrete syntax tree non-recursively, strips
    identifiers, literals, comments, and punctuation, then hashes the
    resulting S-expression.  This captures the structural "shape" of code
    independent of naming and formatting.

    Filtering strategy (spec §6 shape_id):
    - Anonymous nodes (punctuation like ``{``, ``;``, ``(``) are skipped
    - Comment, ERROR, and MISSING nodes are skipped
    - Named leaf nodes (identifiers, literals) emit only their type name
    - Named non-leaf nodes emit ``(type child1 child2 ...)`` structure

    Python does not use this walker. ``py.py`` hashes Python's ``ast``
    instead, which gives a skeleton with no formatting noise and no
    wrapper nodes, and a different hash for the same code. The
    divergence is intended and costs nothing: a ``shape_id`` is only
    compared with another of the same language (``repeat-finder``
    groups by ``(language, shape_id)``), so the two implementations
    never meet. This walker hashes the grammar's CST, so its value is
    stable only for a given grammar version (spec §6, "Identity and
    provenance scheme versioning").
    """
    nodes: list["tree_sitter.Node"] = (
        list(source) if isinstance(source, (list, tuple)) else [cast("tree_sitter.Node", source)]
    )
    if not nodes:
        raise ValueError("compute_shape_id: an empty run of nodes has no shape")
    return mint_shape_id(" ".join(cst_structure(n, keywords, heads, casefold) for n in nodes))


def stamp_shape_ids(analysis: "FileAnalysis") -> None:
    """Give every symbol a node was handed for its ``shape_id`` (WI-gifak).

    THE ONE SHAPE STEP. The base class's per-file loop calls it, and so does
    every analyzer that replaces ``analyze()`` with its own loop and keeps
    its nodes in a :class:`FileAnalysis` (c, csharp, cmake, scheme, racket,
    matlab, r, scss, purescript and others; grep for the name): before it
    existed each such analyzer carried a copy of the loop, or had none. QML,
    which keeps no ``FileAnalysis``, calls :func:`compute_shape_id` itself. The shape is computed from the
    ``shape_from`` the analyzer gave (``FileAnalysis.shape_from_for_symbol``),
    else from the symbol's node (``node_for_symbol``). A shape already set
    (an analyzer that computed it by hand) is never replaced. The maps are
    keyed by symbol id, so where two symbols of a file share one id the node
    belongs to the last of them, and only that one is shaped (as the
    docstring step reads it too).
    """
    sources: dict[str, ShapeSource] = {
        **analysis.node_for_symbol, **analysis.shape_from_for_symbol,
    }
    if not sources:
        return
    last_by_id: dict[str, Symbol] = {sym.id: sym for sym in analysis.symbols}
    for sym_id, source in sources.items():
        sym = last_by_id.get(sym_id)
        if sym is not None and sym.shape_id is None:
            sym.shape_id = compute_shape_id(
                source, analysis.shape_keywords, analysis.shape_keyword_heads,
                analysis.shape_keyword_casefold)


#: How a stable id is written when it is folded into ANOTHER id's hash input
#: (a containing scope, a file anchor, the id an occurrence or route re-mint
#: extends). This is hash input, not a label: it stays fixed whatever label
#: the folded value is displayed with, so relabelling values moves no digest.
#: Changing it moves every nested id, which is a stable-id scheme bump
#: (ADR-0035 §"Value labels").
_NESTED_ID_HASH_LABEL = "sha256:"

#: The labels a stable id may carry: tree-sitter / ``ast``, then SCIP.
_STABLE_ID_LABELS = (STABLE_ID_PREFIX, SCIP_STABLE_ID_PREFIX)


def stable_id_hash_input(value: str) -> str:
    """The text a stable id contributes to another id's hash input.

    A labelled stable id is written with :data:`_NESTED_ID_HASH_LABEL` in
    place of its label, so the digest of an id that folds another id is a
    function of the folded id's DIGEST, not of the label it is displayed
    with. Any other value (an empty containing id, a non-canonical value a
    producer stamped) is returned unchanged.
    """
    for label in _STABLE_ID_LABELS:
        if value.startswith(label):
            return _NESTED_ID_HASH_LABEL + value[len(label):]
    return value


def _is_word_char(ch: str) -> bool:
    """A character of a word (an identifier, keyword or number), ``$`` included:
    it is an identifier character in Java, Kotlin, Scala, Swift, JavaScript and
    PHP, and the positional type parameters are written ``$0``."""
    return ch.isalnum() or ch in "_$"


#: The words a ``'`` may follow and still open a literal: a C/C++ character
#: literal's encoding prefix (``L'a'``, ``u8'a'``), a Rust byte (``b'a'``), a
#: Python string prefix (``b'..'``, ``rb'..'``, ``f'..'``). See :func:`_literal_end`.
_QUOTE_PREFIX = _re.compile(r"[LuUbBrRfF]|u8|[bBrRfF][bBrRfF]")


def _literal_end(text: str, start: int) -> int:
    """The index of the quote closing the literal opened at ``text[start]``, or
    ``-1`` when that character opens none (see :func:`layout_free`)."""
    end = _string_end(text, start, text[start])
    if text[start] != "'":
        return end
    # A ``'`` is a literal only when it closes, and not before a word character:
    # Rust's ``(&'a str, &'b str)`` pairs no lifetimes into a string.
    if end == start or text[end] != "'" or (end + 1 < len(text) and _is_word_char(text[end + 1])):
        return -1
    # Nor right after a word, unless the word is a literal's prefix: that ``'``
    # is a prime (F# and ML ``a' -> b'``), and two primes pair no literal.
    word = start
    while word and _is_word_char(text[word - 1]):
        word -= 1
    if word < start and not _QUOTE_PREFIX.fullmatch(text[word:start]):
        return -1
    return end


#: The languages whose untyped-formula names are content, not code: their
#: whitespace can be meaning, so ``assemble_stable_id`` hashes them as written
#: (``names_are_content``). Every other language's names are hashed
#: :func:`without_layout` (WI-sidus): a name read from a declarator, a dotted
#: path or an object reference (C++ ``operator void *``, a qualified
#: declarator split over lines, Elixir ``Foo . Bar``, Luau ``a . b``, SQL
#: ``app . users``, D ``module a .\n b;``) loses only the whitespace that is
#: layout, and a name with no whitespace hashes as written. The content ones:
#: a CSS selector (``.a .b`` is not ``.a.b``), LaTeX titles and Ansible
#: play/task names (prose), TOML and JSON keys, Meson string arguments, HCL
#: block labels, Blade section names and XML text (string contents).
CONTENT_NAME_LANGUAGES: frozenset[str] = frozenset({
    "css", "latex", "ansible", "toml", "json", "meson", "hcl", "blade", "xml",
})

#: What a formatter writes before a closing bracket when it splits a list over
#: lines (``dart format``, ``rustfmt``, prettier, ``gofmt``): a trailing
#: separator, dropped from a hashed signature by :func:`layout_free`.
_TRAILING_SEPARATORS = {")": (",",), "]": (",",), ">": (",",), "}": (",", ";")}
#: A separator after one of these ends an EMPTY element, which is code, not
#: layout: C#'s array rank ``int[,]`` (not ``int[]``), ``Dictionary<,>``,
#: Haskell's ``(,)``, a sparse array ``[1,,]``.
_EMPTY_ELEMENT_BEFORE = frozenset("([{<,;")
#: After these, a ``|`` opens a union written one member per line (prettier's
#: ``u:\\n  | 'a'\\n  | 'b'``): a leading bar, dropped from a hashed signature.
_LEADING_BAR_AFTER = frozenset({"(", "<", "[", "{", ",", ":", "="})

#: Operators read as one token by :func:`_hash_tokens` (longest first), and
#: the ones written with a space on each side. ``>:`` is not one: a Scala lower
#: bound is a ``>`` that closes no ``<``, and Rust's ``Cow<str>: ToSql`` is a
#: closing ``>`` and a ``:``.
_HASH_OPERATORS = ("<:<", "=:=", "...", "->", "=>", "<-", "::", "<:", "~>", "<~", "==", "!=")
_SPACED_OPERATORS = frozenset({"->", "=>", "<:<", "=:=", "<:", "~>", "<~", "==", "!="})
_OPERATOR_CHARS = frozenset("=!<>+-*/%&|^~?:.@#")
_OPENERS, _CLOSERS = "([{<", ")]}>"

#: A token of a hashed text: its text, its kind (``W`` a word, ``L`` a string
#: or character literal, ``P`` punctuation or an operator), and whether
#: whitespace stood before it.
_HashToken = tuple[str, str, bool]


def without_comments(text: str) -> str:
    """``text`` with each comment written as one space: a ``/* ... */`` (to
    the end when it is not closed) and a ``// ...`` that a line break ends.

    A comment is not code, so it is not a stable-id input (WI-sidus): editing
    ``f(x: /* the id */ string)`` or a doc comment between a union's members
    must move no id. Every typed language whose texts are read from source
    writes comments so; a ``//`` that no line break follows is code (Python's
    floor division in an ``ast``-rendered annotation, which holds no line
    break), and a comment-looking sequence inside a string or character
    literal is the literal's text (:func:`_literal_end`). Called by
    :func:`layout_free` and at the entry of the shared signature normalizers,
    before they split a text at its commas and colons.
    """
    if "/" not in text:
        return text
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        end = _literal_end(text, i) if ch in "\"'`" else -1
        if end >= 0:
            out.append(text[i:end + 1])
            i = end + 1
            continue
        if text.startswith("/*", i):
            close = text.find("*/", i + 2)
            out.append(" ")
            i = len(text) if close < 0 else close + 2
            continue
        if text.startswith("//", i) and "\n" in text[i + 2:]:
            out.append(" ")
            i = text.index("\n", i + 2)
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _hash_tokens(text: str) -> list[_HashToken]:
    """``text`` as tokens: a literal whole, a run of word characters, an
    operator of :data:`_HASH_OPERATORS`, else one character."""
    out: list[_HashToken] = []
    i, gap = 0, False
    while i < len(text):
        ch = text[i]
        if ch.isspace():
            gap, i = True, i + 1
            continue
        end = _literal_end(text, i) if ch in "\"'`" else -1
        if end >= 0:
            out.append((text[i:end + 1], "L", gap))
            gap, i = False, end + 1
            continue
        if _is_word_char(ch):
            j = i + 1
            while j < len(text) and _is_word_char(text[j]):
                j += 1
            out.append((text[i:j], "W", gap))
            gap, i = False, j
            continue
        token = next((op for op in _HASH_OPERATORS if text.startswith(op, i)
                      and not (op == "<:" and text.startswith("::", i + 1))), ch)
        out.append((token, "P", gap))
        gap, i = False, i + len(token)
    return out


def _drop_formatter_separators(tokens: list[_HashToken]) -> list[_HashToken]:
    """``tokens`` without a trailing ``,`` (``;`` before ``}``) that ends a
    non-empty element, nor a leading union ``|`` (see :func:`layout_free`)."""
    out: list[_HashToken] = []
    for token in tokens:
        text, kind = token[0], token[1]
        if (kind == "P" and text in _TRAILING_SEPARATORS and len(out) > 1
                and out[-1][1] == "P" and out[-1][0] in _TRAILING_SEPARATORS[text]
                and out[-2][0][-1] not in _EMPTY_ELEMENT_BEFORE):
            out.pop()
        if kind == "P" and text == "|" and (not out or out[-1][0] in _LEADING_BAR_AFTER):
            continue
        out.append(token)
    return out


def _is_infix_operand(token: Optional[_HashToken]) -> bool:
    """Whether ``token`` can end an operand, so an operator after it is infix
    (``A & B``, ``Error + Send``) and not a prefix (``&mut T``, ``()&Self``)."""
    return token is not None and (token[1] in ("W", "L") or token[0] in ("]", ">"))


def _spaced(before: Optional[_HashToken], prev: _HashToken, cur: _HashToken,
            after: Optional[_HashToken], list_comma: bool, closes_angle: bool) -> bool:
    """Whether one space stands between ``prev`` and ``cur`` in the canonical
    spelling (:func:`layout_free`), decided by the tokens alone. Each choice is
    the spelling most common in analysed source (history: WI-kumoh)."""
    p, c = prev[0], cur[0]
    if prev[1] == cur[1] == "P" and [t[0] for t in _hash_tokens(p + c)] != [p, c]:
        return True  # ``- >`` is not ``->``, ``: :`` not ``::``
    if c == ">" and not closes_angle:
        return prev[1] in ("W", "L") or p in (")", "]")  # Scala ``A >: B``
    if p == "." or c == ".":
        return False
    if c in (",", ";", ")", "]", ">") or p in ("(", "[", "<"):
        return False
    if p in (",", ";"):
        return p == ";" or not list_comma
    if p == ":" and c != ":":
        return True
    if prev[1] == cur[1] == "P" and p in _OPERATOR_CHARS and c in _OPERATOR_CHARS and p not in _CLOSERS:
        return False
    if p == "{" or c == "}":
        return not (p == "{" and c == "}")
    if c == "{":
        return p in (")", "]")
    if p in _SPACED_OPERATORS or c in _SPACED_OPERATORS:
        return True
    if p == "<-" or c == "<-" or c == ":":
        return False
    if p == "=":
        return cur[1] in ("W", "L") or c in ("(", "[", "{")
    if c == "=":
        return after is not None and (after[1] in ("W", "L") or after[0] in ("(", "[", "{"))
    if p == "|" or c == "|":
        return True
    if p in ("&", "+"):
        return _is_infix_operand(before) or (p == "+" and before is not None and before[0] == ")")
    if c in ("&", "+"):
        return _is_infix_operand(prev) or (c == "+" and p == ")")
    if c == "@":
        return prev[1] == "W"  # ``@MainActor @Sendable``
    if p == "?" and c in ("extends", "super"):
        return True  # a Java wildcard ``? extends T``; PHP's nullable ``?string`` has none
    if (p == ">" and cur[1] == "W") or (prev[1] == "L" and cur[1] == "W"):
        return True
    # A Swift attribute and the type it marks: ``@escaping (Int) -> Void``.
    return c == "(" and prev[1] == "W" and before is not None and before[0] == "@"


def layout_free(text: str, *, separators: bool = False) -> str:
    """``text`` in its canonical spacing: what a typed stable id hashes (WI-kumoh).

    Layout is not an id input, so a text is written in ONE spacing whatever
    spacing it came with: it is read as tokens (:func:`_hash_tokens`) and the
    space between two tokens is decided by the tokens alone (:func:`_spaced`).
    None inside a bracket or before a comma; one after a comma inside a type
    (``Map<String, Integer>``) and none after a comma of a list a normalizer
    joined (the top-level parameter list, a decorator list: ``(String,int)``);
    one around ``->``, ``=>``, ``|``, ``==``, an infix ``&`` or ``+``, and a
    ``=`` before a value; one after ``:``. Each choice is the spelling most
    source already uses, so most texts hash as written and only the other
    spellings are rewritten: ``& mut T`` hashes as ``&mut
    T``, ``Map<String,\\n Integer>`` as ``Map<String, Integer>``,
    ``vector<vector<int> >`` as ``vector<vector<int>>``.

    Where whitespace is meaning it is kept as present or absent, as one space:
    between two words (a word is a run of letters, digits, ``_`` and ``$``:
    ``unsigned int``, ``impl Foo for Bar``) and between ``+ +`` or ``- -``
    (``a + ++b`` is not ``a++ + b``). Two punctuation tokens that would read as
    another token when joined keep a space (``- >`` is not ``->``). A string or
    character literal is kept whole, whitespace included (``"a  b"`` is not
    ``"a b"``): one opens at ``"`` or a backtick, and at a ``'`` that closes
    before a non-word character (so a Rust lifetime or an OCaml type variable
    opens none) and does not follow a word other than a literal prefix (so
    the primes of F#'s ``a' -> b'`` pair none, and ``L' '`` / ``b' '`` open
    one). So two texts that differ in more than layout stay apart. A comment
    is not code either: :func:`without_comments` writes it as whitespace
    first.

    With ``separators`` (a signature: types and default values, never a
    name), the punctuation a formatter adds when it splits a list over lines
    is layout too: a ``,`` before a closing bracket (``;`` before ``}``) that
    ends a non-empty element (``int[,]`` keeps its comma), and a ``|`` that
    leads a union. Not for names: ``(,)`` and ``(|>)`` are names.
    A trailing comma separates nothing in a signature of any typed language
    but one: Rust's one-tuple ``(T,)``, which then hashes as ``(T)``; Rust has
    no overloading, so the two cannot share a scope and no ids tie.
    """
    tokens = _hash_tokens(without_comments(text))
    if separators:
        tokens = _drop_formatter_separators(tokens)
    out: list[str] = []
    #: the open brackets, a top-level ``(`` (a list a normalizer joined) as "top"
    stack: list[str] = []
    for index, cur in enumerate(tokens):
        if index:
            prev = tokens[index - 1]
            if prev[1] == cur[1] == "W" or (prev[0] == cur[0] and cur[0] in ("+", "-")):
                space = cur[2]
            else:
                space = _spaced(
                    tokens[index - 2] if index > 1 else None, prev, cur,
                    tokens[index + 1] if index + 1 < len(tokens) else None,
                    not stack or stack[-1] == "top", bool(stack) and stack[-1] == "<",
                )
            if space:
                out.append(" ")
        out.append(cur[0])
        if cur[1] == "P" and cur[0] in _OPENERS:
            stack.append("top" if cur[0] == "(" and not stack else cur[0])
        elif cur[1] == "P" and cur[0] in _CLOSERS:
            opener = _OPENERS[_CLOSERS.index(cur[0])]
            while cur[0] != ">" and stack and stack[-1] == "<":
                stack.pop()  # a ``<`` a comparison left open
            if stack and stack[-1] in (opener, "top" if opener == "(" else opener):
                stack.pop()
    return "".join(out)


def without_layout(text: str) -> str:
    """``text`` without the whitespace that is layout, and nothing else changed.

    Read as :func:`layout_free` reads a text (:func:`_hash_tokens`: literals
    whole, words, operators), then written with no whitespace between two
    tokens except where whitespace is meaning: one space between two words
    (``unsigned int``), between ``+ +`` / ``- -``, between two punctuation
    tokens that would read as another token joined (``- >``), and between a
    literal and a word (``'x' y``: ``y'x'`` would read a prime). Unlike :func:`layout_free` it adds no space, so a text with no
    whitespace is returned as it is (``operator==``, ``doThing:with:``) and
    only a text that holds whitespace can change (WI-sidus): ``group( 'ci' )``
    -> ``group('ci')``, ``V ::\n  run`` -> ``V::run``.
    """
    if not any(ch.isspace() for ch in text):
        return text
    tokens = _hash_tokens(text)
    out: list[str] = []
    for index, cur in enumerate(tokens):
        if index and cur[2]:
            prev = tokens[index - 1]
            if ((prev[1] == cur[1] == "W") or (prev[0] == cur[0] and cur[0] in ("+", "-"))
                    or {prev[1], cur[1]} == {"L", "W"}
                    or (prev[1] == cur[1] == "P"
                        and [t[0] for t in _hash_tokens(prev[0] + cur[0])] != [prev[0], cur[0]])):
                out.append(" ")
        out.append(cur[0])
    return "".join(out)


def assemble_stable_id(
    kind: str,
    param_count: int,
    arity_flags: str,
    decorators: str,
    containing_stable_id: str,
    name: str,
    qualified_name: str,
    occurrence_index: int = 0,
    *,
    is_async: bool = False,
    names_are_content: bool = False,
) -> StableId:
    """The single untyped-tier stable_id hash formula (ADR-0035 §1).

    ``sha256(kind:param_count:arity_flags:decorators:containing_stable_id
             :name:qualified_name:occurrence_index[:async])``

    ``is_async`` appends ``:async`` for an async (Kotlin: ``suspend``)
    declaration: the caller gets a coroutine or future, a different contract,
    so the id changes; every non-async id is the formula without the suffix.

    ``containing_stable_id`` enters the hash as :func:`stable_id_hash_input`
    writes it (the digest, not the display label), so relabelling ids moves
    no digest.

    This is the one place the formula lives; both :meth:`TreeSitterAnalyzer.compute_stable_id`
    (the tree-sitter path) and the Python analyzer's ``_compute_stable_id`` (the AST path)
    call it, so they cannot diverge (WI-gitun, INV-tazaj).

    The ``qualified_name`` slot carries the FULL enclosing scope chain (enclosing classes →
    enclosing functions → local name), which is what makes two same-local-name symbols in
    distinct scopes hash distinctly (ADR-0035 §1 "unique within run"). A body signature
    is deliberately ABSENT: structural identity is ``shape_id``'s job, and folding the member set
    here would churn the class id on every member add/remove (violating §1 "survives body
    edits").

    ``name`` and ``qualified_name`` are hashed :func:`without_layout`, so a
    name read from source text keeps its id when the source is reformatted
    (WI-sidus), unless ``names_are_content`` (passed for the languages of
    :data:`CONTENT_NAME_LANGUAGES`, whose names' whitespace can be meaning:
    a CSS selector's descendant combinator): then they are hashed as written.

    ``occurrence_index`` is the §1 within-scope ordinal — a tiebreaker for two definitions that
    are otherwise hash-identical in one scope (e.g. conditional redefinition). It defaults to
    ``0``; the slot is present so populating it never requires a scheme bump (§6 "one atomic
    bump").
    """
    if not names_are_content:
        name, qualified_name = without_layout(name), without_layout(qualified_name)
    # The modifiers and attributes a producer read from source (a just
    # recipe's ``[group( 'ci' )]``) are hashed without their layout (WI-sidus).
    decorators = without_layout(decorators)
    sig = (
        f"{kind}:{param_count}:{arity_flags}:{decorators}"
        f":{stable_id_hash_input(containing_stable_id)}:{name}:{qualified_name}:{occurrence_index}"
        f"{_ASYNC_SUFFIX if is_async else ''}"
    )
    return _short_sha256(sig)


#: Appended to either stable_id formula's hash input for an async declaration.
_ASYNC_SUFFIX = ":async"

#: Token types that mark a declaration async: ``async`` (JS/TS, Rust, C#,
#: Swift, Hack, Dart's body marker), ``async*`` (a Dart async generator) and
#: ``suspend`` (Kotlin).
_ASYNC_MARKER_TOKENS = frozenset({"async", "async*", "suspend"})


def declares_async(node: "tree_sitter.Node") -> bool:
    """True when ``node`` declares itself async, read from its own tokens.

    Looks at the node's direct children and inside its modifier wrappers
    (Rust ``function_modifiers``, C# ``modifier``, Kotlin ``modifiers`` /
    ``function_modifier``), never into a body or parameter list, so an async
    closure inside a function does not make the function async. Pass the node
    that carries the marker: the declaration in most grammars, the
    ``function_body`` in Dart.
    """
    pending = list(node.children)
    while pending:
        child = pending.pop()
        if child.type in _ASYNC_MARKER_TOKENS:
            return True
        if "modifier" in child.type:
            pending.extend(child.children)
    return False


#: A declaration's symbol, keyed by where its declaration node starts.
SymbolsAt = Dict[tuple[int, int], Symbol]


def symbols_at(symbols: "Sequence[Symbol]", file_path: Optional[str] = None) -> SymbolsAt:
    """Index symbols by the ``(start_line, start_col)`` of the node declaring them.

    THE RULE (INV-mozas, INV-midag): an enclosing symbol is found by the
    declaration's POSITION, never its name. A walk up from a call reaches the
    declaration node that contains it, and that node IS the symbol's node, so
    its start position identifies the symbol exactly. A name does not: two
    methods ``parse`` in two classes of one file, an Erlang ``-ifdef``/``-else``
    pair, an Elixir function per arity or a C ``#ifdef`` alternative share one,
    and a name-keyed lookup returns whichever registered last, anchoring call
    edges to a function that does not contain them.

    It works only where the symbol's span starts at the declaration node the walk
    reaches. Each analyzer adopting it verifies that for its own grammar, since
    a symbol spanning from its annotations would start earlier than the node.
    ``file_path`` filters a repo-wide list down to one file.
    """
    return {
        (s.span.start_line, s.span.start_col): s
        for s in symbols
        if s.span is not None and (file_path is None or s.path == file_path)
    }


def symbol_declared_by(node: Any, index: SymbolsAt) -> Optional[Symbol]:
    """The symbol whose declaration node is ``node``, or None when it has none
    (a local function the analyzer does not emit, a ``quote``-d def)."""
    return index.get((node.start_point[0] + 1, node.start_point[1]))


def enclosing_declared_symbol(
    node: Any, index: SymbolsAt, node_types: AbstractSet[str],
) -> Optional[Symbol]:
    """The nearest ancestor of ``node`` of one of ``node_types`` that HAS a symbol.

    A call in a type's body but in no function (a Ruby class-body
    ``include``, a Scala ``object``'s ``val``, a Swift or Kotlin property
    initialiser, a Swift ``init`` the analyzer emits no symbol for) is anchored
    on that type rather than dropped or pushed out to the file (INV-bamij). Keyed by the
    declaration's POSITION (:func:`symbol_declared_by`), never its name; an
    ancestor with no symbol is walked past.
    """
    current = node.parent
    while current is not None:
        if current.type in node_types:
            sym = symbol_declared_by(current, index)
            if sym is not None:
                return sym
        current = current.parent
    return None


def make_file_stable_id(language: str, path: str) -> StableId:
    """Stable identity for ``kind="file"`` Symbols (INV-sotiv).

    Identity formula: ``sha256("file:{language}:{path}")[:16]``. Path is the
    repo-relative file path (set by ``all_analyzers``' normalisation pass).
    Two files at the same path but in different languages (rare — typically
    the language is determined by the file's extension) get distinct
    stable_ids; the path itself is the dominant identity component.
    """
    return _short_sha256(f"file:{language}:{path}")


def make_module_stable_id(language: str, path: str, name: str) -> StableId:
    """Stable identity for ``kind="module"`` Symbols (INV-sotiv).

    Identity formula: ``sha256("module:{language}:{path}:{name}")[:16]``. The
    declaring file ``path`` is folded in (ADR-0035 §4): module
    names are file-scoped local identifiers (e.g. two Verilog ``module counter``
    in distinct files), so without the path they collapse cross-file. Mirrors
    :func:`make_variable_stable_id` / :func:`make_export_stable_id`.
    """
    return _short_sha256(f"module:{language}:{path}:{name}")


def make_dependency_stable_id(language: str, path: str, name: str) -> StableId:
    """ADR-0035 §4: stable identity for ``kind="dependency"`` Symbols — one node per
    manifest declaration.

    Identity formula: ``sha256("dependency:{language}:{path}:{name}")[:16]``. The declaring
    manifest ``path`` is folded in (WI-titiz): a package declared in N manifests becomes N
    nodes, each keeping its own version constraint and provenance. ``(ecosystem, name)`` is a
    presentation-time aggregation key, never an identity key. The language namespace still
    separates ``requests`` (PyPI) from ``requests`` (npm). For a synthetic package stand-in
    with no declaring manifest (an unresolved import), callers pass ``path=""``.
    """
    return _short_sha256(f"dependency:{language}:{path}:{name}")


def make_variable_stable_id(language: str, path: str, name: str) -> StableId:
    """Stable identity for ``kind="variable"`` Symbols (INV-sotiv).

    Identity formula: ``sha256("variable:{language}:{path}:{name}")[:16]``.
    Variables of the same name in different files get distinct stable_ids
    because the file path is the dominant identity component for a
    module-level binding.
    """
    return _short_sha256(f"variable:{language}:{path}:{name}")


def make_export_stable_id(language: str, path: str, name: str) -> StableId:
    """Stable identity for ``kind="export"`` Symbols (INV-sotiv).

    Identity formula: ``sha256("export:{language}:{path}:{name}")[:16]``.
    Exports are file-scoped, so ``(path, name)`` is the natural identity.

    Two producers emit this kind (``producer_coherence.find_emitted_symbol_kinds``
    lists them): bash, one Symbol per exported VARIABLE per file (``export -f``
    of a function emits none), and json_config, one per ``package.json``
    ``exports`` entry. A Python ``__all__`` entry, an ES named export and a
    Rust ``pub use`` emit no ``export`` Symbol; js_ts's ``kind="export"`` is a
    ``UsageContext``, which has no stable id.
    """
    return _short_sha256(f"export:{language}:{path}:{name}")


def make_doc_stable_id(
    language: str, path: str, kind: str, name: str, start_line: int, end_line: int,
    scope: "Sequence[str]" = (),
) -> StableId:
    """Stable identity for documentation / config noise-node Symbols.

    Identity formula:
    ``sha256("doc:{language}:{path}:{kind}:{scope/.../name}")[:16]``.

    Used directly by doc/config analyzers such as markdown and gitignore (their
    ``section`` / ``code_block`` / ``link`` / ``pattern`` Symbols — all
    ``_NOISE_KINDS``, absent from default output), and through
    :func:`make_doc_symbol_ids` by the doc/markup/template family. The output
    has the canonical ``hgstableid<N>:<16hex>`` shape.

    These doc nodes routinely share a ``name`` (anonymous code blocks are all
    ``"code"``; a file can repeat a heading), so the payload folds in ``kind``
    and ``scope``, the chain the producer nests the node in (an INI setting's
    section, a KDL node's parents). Two nodes still identical after it (two
    anonymous ``code`` blocks under one heading) are a same-scope tie that
    :func:`split_within_file_stable_id_collisions` orders.

    Line numbers stay out of the hash (ADR-0035 §3): with the span in it,
    deleting or inserting any line above a doc node would move its id
    (WI-tusad). ``start_line`` / ``end_line`` are still accepted, since every
    caller has them for the node id, but are not hashed.
    """
    del start_line, end_line  # kept for the callers; not hashed (see above)
    chain = "/".join((*scope, name))
    return _short_sha256(f"doc:{language}:{path}:{kind}:{chain}")


def make_doc_symbol_ids(
    language: str, path: str, kind: str, name: str, start_line: int, end_line: int,
    scope: "Sequence[str]" = (),
) -> tuple[NodeId, StableId]:
    """Mint the ``(node.id, stable_id)`` PAIR for a doc/markup/template Symbol
    together, from one argument set (INV-dulah).

    The doc/markup/template analyzer family (e.g. rst/scss/vue/svelte/puppet/
    robot/astro/twig/pony/sparql/kdl) needs both the raw composite ``Symbol.id``
    and the canonical ``stable_id``. Minting both here, from the same
    ``(language, path, kind, name, start_line, end_line)`` tuple, keeps the two
    identities from drifting apart (e.g. ``stable_id == raw id``, WI-rijup) and
    gives the family one definition instead of per-analyzer copies.

    ``node.id`` is the canonical ADR-0036 grammar, minted by delegating to
    :func:`make_symbol_id` — this helper does NOT re-implement the format. The
    delegation is the point: an f-string copy of the grammar opts out of the
    shared minter's guarantees. The canonical right-anchored parse
    (``span, name, kind = parts[-3:]``) must find span, name and kind in their
    slots; a hand-built shape such as
    ``"{language}:{path}:{kind}:{start_line}:{name}"`` puts the kind word in the
    span slot and fails ``id_format`` with ``malformed_span_segment``.

    Delegating also inherits the always-on name-slot sanitization
    (``':' -> '.'``, WI-sikar): svelte's ``on:click`` event symbols would
    otherwise carry an id name-slot of ``button:click``, whose colon shifts every
    right-anchored slot.

    The markdown/gitignore analyzers mint the canonical shape themselves and do
    not use this helper.

    ``stable_id`` is the canonical ``hgstableid<N>:<16hex>`` from
    :func:`make_doc_stable_id`.

    ``path`` is coerced with ``str()`` so callers may pass ``str`` or
    ``pathlib.Path`` (the family is split between the two).
    """
    spath = str(path)
    symbol_id = make_symbol_id(language, spath, start_line, end_line, name, kind)
    stable_id = make_doc_stable_id(language, spath, kind, name, start_line, end_line, scope)
    return symbol_id, stable_id


def make_project_stable_id(name: str) -> StableId:
    """Stable identity for ``kind="project"`` Symbols (INV-sotiv).

    Identity formula: ``sha256("project:{name}")[:16]``. Projects are
    repo-level and language-agnostic, so the bare name suffices.
    """
    return _short_sha256(f"project:{name}")


def make_interface_stable_id(language: str, path: str, name: str) -> StableId:
    """Stable identity for ``kind="interface"`` Symbols (INV-sotiv).

    Identity formula: ``sha256("interface:{language}:{path}:{name}")[:16]``. The declaring file
    ``path`` is folded in (ADR-0035 §4): interface names are file-scoped declarations that
    routinely repeat across files (e.g. every TS file can declare ``interface Props``), so
    without the path they collapse cross-file. The language namespace still separates a C#
    ``IRepository`` from a TypeScript ``IRepository``.
    """
    return _short_sha256(f"interface:{language}:{path}:{name}")


def make_type_stable_id(language: str, path: str, name: str) -> StableId:
    """Stable identity for ``kind="type"`` Symbols (INV-sotiv).

    Identity formula: ``sha256("type:{language}:{path}:{name}")[:16]``. The declaring file
    ``path`` is folded in (ADR-0035 §4): type/type-alias names are file-scoped and commonly
    repeat (``type Id``, ``type User``), so without the path they collapse cross-file. Used for
    named type declarations (Rust ``type`` aliases, TypeScript ``type`` statements, etc.).
    """
    return _short_sha256(f"type:{language}:{path}:{name}")


def make_declaration_stable_id(kind: str, language: str, path: str, name: str) -> StableId:
    """Stable identity for container/declaration Symbol kinds (WI-rihob).

    Identity formula: ``sha256("{kind}:{language}:{path}:{name}")[:16]`` — the
    same file-scoped, name-in-hash shape as :func:`make_interface_stable_id` and
    :func:`make_type_stable_id` (ADR-0035 §4), generalized over ``kind``. Covers
    the named-declaration container kinds — ``class`` / ``struct`` / ``enum`` /
    ``trait`` / ``protocol`` / ``contract`` — that the tree-sitter producers
    (js_ts and its csharp/rust/swift/solidity/wgsl analogues) construct with a
    ``shape_id=`` but no ``stable_id=``.

    The declaring ``path`` is folded in because these names routinely repeat
    across files (every module can declare ``class Config``); ``kind`` is
    threaded into the hash so a ``class Widget`` and a same-named ``struct
    Widget`` in one file stay distinct (mirroring the kind-prefix that separates
    interface/type). ``language`` namespaces a C# ``IRepository`` from a
    TypeScript one.

    Per D3a/D3b (ADR-0035): this survives line drift and body edits (adding a
    method does not churn the class id — members are not in the hash) and churns
    on rename/move (name is in the hash; move-tracking is delegated to
    ``shape_id``/``fingerprint``). It is the backstop shape, not the typed tier:
    a class has no parameter signature, so — like its interface/type siblings —
    it uses the name-scoped key rather than :func:`make_typed_stable_id`.
    """
    return _short_sha256(f"{kind}:{language}:{path}:{name}")


def make_protocol_stable_id(category: str, *parts: str) -> StableId:
    """Canonical-shape stable_id for protocol linker stand-ins (INV-hunup).

    Identity formula: ``sha256("{category}:{parts joined by colon}")[:16]``.
    Used by linkers that emit ADR-0031 Class B synthetic Symbols, in place of
    an ad-hoc f-string (e.g. ``f"{queue_type}:{topic}"`` in message_queue or
    ``f"{type_name}.{field_name}"`` in graphql_resolver). An ad-hoc value lands
    in one of the non-canonical shapes:

    * ``raw_hex_64`` — full ``hashlib.sha256(...).hexdigest()`` without
      a label.
    * ``colon_1`` / ``colon_2`` — composite name with no namespace prefix.
    * ``no_colon`` — bare event/method name with no disambiguator.

    This factory guarantees the canonical ``hgstableid<N>:<16hex>`` schema the
    ``_check_stable_id_format`` validator enforces.

    Args:
        category: Linker family namespace (e.g. ``"db_query"``,
            ``"message_queue"``, ``"event_sourcing"``,
            ``"graphql_resolver"``). Keeps two linkers' Symbols with
            structurally similar identity tuples from colliding.
        parts: Identity-carrying values. Stringified and concatenated
            with ``:`` separators before hashing. Order matters — the
            caller controls disambiguator priority.

    Returns:
        A ``hgstableid<N>:<16hex>``-shaped string suitable for direct use as
        ``Symbol.stable_id``.
    """
    key = ":".join((category,) + tuple(parts))
    return _short_sha256(key)


def _declaration_kind_stable_id(sym: Symbol) -> StableId:
    """Backstop factory for container/declaration kinds (WI-rihob)."""
    return make_declaration_stable_id(sym.kind, sym.language, sym.path, sym.name)


# Mapping from Symbol.kind to the factory function used by
# populate_kind_stable_ids (the table the spec records, §6 backstop). A kind NOT present
# here falls to the backstop FLOOR (:func:`floor_stable_id_key`, ADR-0035 §1):
# the same ``{kind}:{language}:{path}:{name}`` shape, but stamped only when the
# key is unique in its file. A kind earns a row here only when its identity is
# not the floor shape (``file`` hashes the path alone, ``project`` the name
# alone) or when same-name members of the kind in one file are same-scope ties
# that the occurrence pass may order.
#
# The container/declaration kinds (class/struct/enum/trait/protocol/contract)
# are backstopped here because the tree-sitter producers (js_ts and its
# csharp/rust/swift/solidity/wgsl analogues) construct them with ``shape_id=``
# but no ``stable_id=``; they share interface/type's file-scoped name-in-hash
# shape via :func:`make_declaration_stable_id` (WI-rihob).
_KIND_STABLE_ID_FACTORIES = {
    "file": lambda s: make_file_stable_id(s.language, s.path),
    "module": lambda s: make_module_stable_id(s.language, s.path, s.name),
    "dependency": lambda s: make_dependency_stable_id(s.language, s.path, s.name),
    "variable": lambda s: make_variable_stable_id(s.language, s.path, s.name),
    "export": lambda s: make_export_stable_id(s.language, s.path, s.name),
    "project": lambda s: make_project_stable_id(s.name),
    "interface": lambda s: make_interface_stable_id(s.language, s.path, s.name),
    "type": lambda s: make_type_stable_id(s.language, s.path, s.name),
    "class": _declaration_kind_stable_id,
    "struct": _declaration_kind_stable_id,
    "enum": _declaration_kind_stable_id,
    "trait": _declaration_kind_stable_id,
    "protocol": _declaration_kind_stable_id,
    "contract": _declaration_kind_stable_id,
    # The generic kind-scoped formula for a "template" symbol minted before the
    # linkers (META-nomiz). The view-template linker's own templates are minted
    # AFTER this backstop runs, so this row never reaches them; they stamp their
    # own id (INV-fufij, overload_arity.pass_minted_stable_id).
    "template": _declaration_kind_stable_id,
}


def floor_stable_id_key(
    kind: Optional[str],
    language: Optional[str],
    path: Optional[str],
    name: Optional[str],
) -> Optional[StableId]:
    """The backstop FLOOR key for a symbol, or ``None`` when the floor does not
    apply (ADR-0035 §1, WI-motiz).

    The floor is :func:`make_declaration_stable_id` over ``(kind, language,
    path, name)``. It applies to a symbol that carries a language and whose
    kind has no entry in ``_KIND_STABLE_ID_FACTORIES``: a ``language=None``
    stand-in takes its identity from :func:`make_synthetic_symbol_identity`,
    and a table kind takes its table formula. A missing ``kind``, ``path`` or
    ``name`` (a partial record) yields ``None``.

    One definition, two readers: :func:`populate_kind_stable_ids` stamps it,
    and ``spec_validator.compute_stable_id_stats`` recomputes it from the
    emitted records to disclose ``floor_cohort`` / ``floor_abstained``. Because
    the key is a pure function of the node's own fields, a consumer can tell a
    floor value from a producer value without a provenance field.
    """
    if kind is None or language is None or path is None or name is None:
        return None
    if kind in _KIND_STABLE_ID_FACTORIES:
        return None
    return make_declaration_stable_id(kind, language, path, name)


def is_table_kind(kind: str) -> bool:
    """True when the backstop owns ``kind``'s identity with a table formula.

    A table kind (``file``, ``module``, ``variable``, ``class``, ``template``
    ...; ``_KIND_STABLE_ID_FACTORIES``) takes its table value from
    :func:`populate_kind_stable_ids`; every other kind with no producer value
    falls to the floor. A producer that emits a mix (a GraphQL ``type`` beside
    an ``input``, a TOML ``project`` beside a ``table``) mints its own formula
    for the floor kinds and leaves the table kinds to their table formula:
    replacing a table value would change a value already computed, which
    ADR-0035 §6 governs.
    """
    return kind in _KIND_STABLE_ID_FACTORIES


def populate_kind_stable_ids(symbols: list[Symbol]) -> None:
    """Backstop: fill missing ``Symbol.stable_id`` by kind (INV-sotiv).

    Runs at the orchestrator chokepoint (``analyze.all_analyzers`` after
    path normalisation, before the linkers) and mutates ``symbols`` in place.
    Producers that already computed a ``stable_id`` (functions and methods
    via ``make_typed_stable_id``; Python functions/methods/classes via
    py.py's ``_compute_stable_id``; routes via ``make_route_stable_id``; etc.)
    keep priority — this backstop never overrides a non-``None`` value.

    **Table kinds.** A ``None`` symbol whose kind is in
    ``_KIND_STABLE_ID_FACTORIES`` (``file``, ``module``, ``dependency``,
    ``variable``, ``export``, ``project``, ``interface``, ``type``; the
    container kinds ``class`` / ``struct`` / ``enum`` / ``trait`` /
    ``protocol`` / ``contract``; ``template``; spec §6 backstop) takes its table
    formula. Two same-name members of one table kind in a file share the key
    and are split later by :func:`split_within_file_stable_id_collisions`.

    **The floor (WI-motiz, ADR-0035 §1).** Every other ``None`` symbol with a
    language is a floor candidate, keyed by :func:`floor_stable_id_key`. A
    candidate is stamped with its floor key iff the key is unique among the
    file's floor candidates and no other symbol in the file already holds it;
    otherwise it stays ``None``. The occurrence index must never disambiguate a
    floor key: the key has no scope chain, arity or decorators, so a floor
    collision (GDScript ``run`` in inner classes ``A`` / ``B``, both named
    ``run``) is no same-scope tie,
    and an emission-order ordinal over it would move an id onto a different
    symbol when an earlier sibling is deleted. A null means "this run cannot
    back an identity"; a moved id is a wrong join that no validator can see.
    Leaving the group ``None`` keeps it out of the split pass by construction
    (that pass skips ``None``).
    """
    floor_groups: dict[tuple[str, StableId], list[Symbol]] = {}
    held: set[tuple[str, str]] = set()
    for sym in symbols:
        if sym.stable_id is None:
            factory = _KIND_STABLE_ID_FACTORIES.get(sym.kind)
            if factory is None:
                key = floor_stable_id_key(sym.kind, sym.language, sym.path, sym.name)
                if key is not None:
                    floor_groups.setdefault((sym.path, key), []).append(sym)
                continue
            sym.stable_id = factory(sym)
        held.add((sym.path, sym.stable_id))
    for file_key, group in floor_groups.items():
        if len(group) == 1 and file_key not in held:
            group[0].stable_id = file_key[1]


def mint_stand_in_fingerprint(node_id: str) -> str:
    """The fingerprint of a ``language=None`` stand-in: its label and the first 16 hex of ``sha256(node_id)``.

    A Class-B stand-in (ADR-0031) has no source the central
    ``stamp_symbol_fingerprints`` pass could hash, so its producer stamps an
    identity-derived value and the post-pass keeps it (spec "``fingerprint``":
    the one documented second shape). This is the one place the formula is
    written (ADR-0034): the linkers that mint such nodes and the
    :func:`make_synthetic_symbol_identity` backstop call it, and
    ``test_stand_in_fingerprint.py`` fails on an inline copy.

    The value carries the label of its own scheme,
    ``STAND_IN_FINGERPRINT_PREFIX`` (``STAND_IN_FINGERPRINT_SCHEME``), as
    every identity value carries its scheme's (ADR-0035 §"Value labels").
    Not ``SYMBOL_FINGERPRINT_PREFIX``: that label names the source subtree
    walk, a different algorithm. The digest after the label is the value
    the unlabelled form had. A fingerprint is not a ``stable_id`` input.
    """
    return STAND_IN_FINGERPRINT_PREFIX + hashlib.sha256(node_id.encode()).hexdigest()[:16]


def make_synthetic_symbol_identity(
    sym: Symbol, occurrence: int = 0,
) -> tuple[StableId, str, str]:
    """Chokepoint resolver: derive ``(stable_id, display_label, fingerprint)``
    for a Class-B synthetic stand-in Symbol from its already-set fields.

    **Injective stable_id (ADR-0035 §1 zero-by-design-collisions).** The key is
    ``(protocol_origin, kind, path, name, occurrence)`` hashed via
    :func:`make_protocol_stable_id`. Every component earns its place:

    * ``kind`` separates a *definition* from a *reference* to the same name
      (e.g. an ``@objc func`` from a ``#selector`` use-site).
    * ``path`` separates same-named stand-ins minted in different files.
    * ``occurrence`` — a deterministic within-``(protocol_origin, kind, path,
      name)`` index assigned by the caller — separates *role-distinct same-name
      siblings* the producing linker leaves otherwise-identical (e.g. a CRDT
      writer and an observer on the same channel, both ``kind="function"`` with
      ``name=channel``; or two call sites to the same target in one file).

    A coarser ``(protocol_origin, name)`` key would manufacture by-design
    collisions on exactly those families — turning an honest
    ``stable_id=None`` into a *wrong, colliding* value — so the key is the full
    injective tuple uniformly, not a per-kind LOGICAL/SITE branch. **Line
    numbers stay out of the hash** (occurrence, not line — the ADR-0035 §3 SITE
    rule applied uniformly): a freshly-stamped id churns only when same-key
    siblings in a file are added/removed/reordered, not on unrelated edits.

    The node's language is not a hash input: ``make_protocol_stable_id`` takes
    a *category*, not a language. ADR-0036 binds the lang slot of a
    ``language=None`` stand-in's id to ``discovery_language or language``,
    but ``node.id`` is owned by the producing linker; this resolver does not
    re-key it.
    """
    stable_id = make_protocol_stable_id(
        sym.protocol_origin, sym.kind, sym.path, sym.name, str(occurrence),
    )
    # display_label (ADR-0032): a human-readable stand-in label. The Symbol's
    # ``name`` already carries the protocol-qualified identity for these nodes,
    # so it is the honest display string. Stamping it gives Class-B stand-ins
    # a display_label (META-huvuh).
    display_label = sym.name
    # fingerprint: the central ``stamp_symbol_fingerprints`` pass cannot
    # fingerprint a ``language=None`` symbol (no grammar), so stamp here, with
    # the factory the Class-B linkers that stamp their own also call.
    fingerprint = mint_stand_in_fingerprint(sym.id)
    return stable_id, display_label, fingerprint


def populate_synthetic_class_b_identity(symbols: list[Symbol]) -> None:
    """Backstop identity/display stamping for Class-B synthetic protocol-synth
    Symbols.

    A Class-B stand-in (ADR-0031: ``language is None`` AND ``protocol_origin``
    set) minted by a linker may ship without ``stable_id`` / ``display_label`` /
    ``fingerprint`` (ipc, openapi, phoenix_ipc, solidity_abi and swift_objc
    mint theirs with no ``stable_id``; wasm_bindgen, yjs_crdt and crypto_flow
    pass ``stable_id=None``). This
    post-*linker* orchestrator pass — a sibling to
    :func:`populate_kind_stable_ids`, run AFTER linkers extend ``symbols`` —
    fills those three fields via the :func:`make_synthetic_symbol_identity`
    chokepoint, each under a per-field skip-if-set guard so it NEVER overrides
    an existing value. Identity-neutral: self-stamping linkers (message_queue /
    event_sourcing / database_query) and any pre-existing value are preserved
    byte-for-byte; only ``None`` fields are filled.

    The stable_id key is injective over ``(protocol_origin, kind, path, name,
    occurrence)`` so two distinct Class-B nodes can never share a stable_id
    (ADR-0035 §1). The within-key ``occurrence`` index is pre-assigned here in a
    deterministic ``(span, id)`` order so it is stable run-to-run regardless of
    symbol-list order.

    This pass NEVER writes ``supply_chain_tier`` / ``supply_chain_reason``
    (WI-lidig): the annotator classifies every node whose
    ``supply_chain_classified`` is False via the path classifier, and a
    constructor given a tier or reason sets that flag, so stamping one here
    would skip the classification.
    """
    # Pre-assign occurrence indices for every Class-B null-stable_id node,
    # grouped by (protocol_origin, kind, path, name) and ordered deterministically
    # by (span, id), so role-distinct same-name siblings (and repeated sites) get
    # distinct, line-independent stable_ids.
    occurrence_of: dict[int, int] = {}
    null_class_b = [
        s for s in symbols
        if s.language is None and s.protocol_origin is not None
        and s.stable_id is None
    ]
    counters: dict[tuple[str | None, str, str, str], int] = {}
    for s in sorted(
        null_class_b,
        key=lambda s: (
            s.protocol_origin, s.kind, s.path, s.name,
            s.span.start_line if s.span else 0,
            s.span.start_col if s.span else 0,
            s.id,
        ),
    ):
        key = (s.protocol_origin, s.kind, s.path, s.name)
        occ = counters.get(key, 0)
        occurrence_of[id(s)] = occ
        counters[key] = occ + 1

    for sym in symbols:
        if sym.language is not None or sym.protocol_origin is None:
            continue  # not a Class-B synthetic stand-in
        stable_id, display_label, fingerprint = make_synthetic_symbol_identity(
            sym, occurrence=occurrence_of.get(id(sym), 0),
        )
        if sym.stable_id is None:
            sym.stable_id = stable_id
        if sym.display_label is None:
            sym.display_label = display_label
        if sym.fingerprint is None:
            sym.fingerprint = fingerprint


# ADR-0035 §3 LOGICAL families: external targets that exist once regardless of
# how many code sites reference them (a message-queue topic, an event channel).
# Their linkers mint one Class-B stand-in per reference SITE — all sharing the
# LOGICAL stable_id — so they dedup to one hub node per logical thing. (SITE-axis
# stand-ins like http / sql call_sites carry a DIFFERENT protocol_origin and are
# occurrence-indexed instead, below.)
#
# graphql is deliberately EXCLUDED. The `graphql` protocol_origin is shared by two
# producers on DIFFERENT identity axes: graphql_resolver.py (resolver fields, a
# canonical sha256 LOGICAL key) AND graphql.py's client call-sites (one stand-in per
# call, keyed on the raw operation_name — SITE-axis). A coarse origin-only dedup
# would silently collapse distinct client call sites (and their per-call metadata)
# across files, so graphql collisions flow to the SITE occurrence-index pass instead.
# Cross-file graphql collisions remain open, tracked with the top-level tree-sitter
# file-identity family (INV-zudob).
_LOGICAL_DEDUP_PROTOCOL_ORIGINS = frozenset({"message_queue", "event_sourcing"})


def _occurrence_sort_key(sym: Symbol) -> tuple[int, int, int, int, str]:
    """Deterministic within-group order (ADR-0043 §6): span position, then id.

    A span-less Symbol sorts as position zero (as a ``Span(0, 0, 0, 0)``
    would), with ``sym.id`` as the deterministic tie-breaker.
    """
    sp = sym.span
    if sp is None:
        return (0, 0, 0, 0, sym.id)
    return (sp.start_line, sp.start_col, sp.end_line, sp.end_col, sym.id)


def dedup_logical_synthetic_identities(
    symbols: list[Symbol], edges: list[Edge]
) -> int:
    """ADR-0035 §3 LOGICAL dedup: collapse duplicate external-target stand-ins.

    Message-queue / event-channel topics are LOGICAL nodes — "one node per logical
    thing, deduped" (ADR-0035 §3). Their linkers emit one Class-B Symbol per
    reference SITE (each with its own ``id``), all sharing the LOGICAL
    ``stable_id``. (graphql is excluded — see
    :data:`_LOGICAL_DEDUP_PROTOCOL_ORIGINS`.) This collapses each duplicate group to one
    survivor (deterministic by span/id) and rewires EVERY edge endpoint
    (``src`` / ``dst`` / ``derived_from``) that pointed at a dropped node to the
    survivor — so a topic's full publisher/subscriber connectivity lands on the
    one hub node (the caller's ``deduplicate_edges`` then collapses the now-
    identical rewired edges). Returns the count of dropped duplicate Symbols.

    Runs post-linker (AFTER the enclosure post-pass wires per-site ``uses`` edges,
    so they survive on the hub) and BEFORE ``finalize`` (R1: set membership is
    final on finalize entry). Keyed on ``stable_id`` so only true logical
    duplicates collapse; SITE-axis stand-ins (http / sql call_sites, whose
    protocol_origin is not in :data:`_LOGICAL_DEDUP_PROTOCOL_ORIGINS`) are left
    for :func:`split_within_file_stable_id_collisions`.
    """
    groups: dict[str, list[Symbol]] = {}
    for sym in symbols:
        if (
            sym.protocol_origin in _LOGICAL_DEDUP_PROTOCOL_ORIGINS
            and sym.stable_id is not None
        ):
            groups.setdefault(sym.stable_id, []).append(sym)
    id_remap: dict[str, NodeId] = {}
    dropped: set[int] = set()
    for group in groups.values():
        if len(group) < 2:
            continue
        survivor = min(group, key=_occurrence_sort_key)
        for sym in group:
            if sym is survivor:
                continue
            id_remap[sym.id] = survivor.id
            dropped.add(id(sym))
    if not id_remap:
        return 0
    symbols[:] = [s for s in symbols if id(s) not in dropped]
    for edge in edges:
        changed = False
        if edge.src in id_remap:
            edge.src = id_remap[edge.src]
            changed = True
        if edge.dst in id_remap:
            edge.dst = id_remap[edge.dst]
            changed = True
        if edge.derived_from and any(x in id_remap for x in edge.derived_from):
            edge.derived_from = [id_remap.get(x, x) for x in edge.derived_from]
        if changed:
            # Force the caller's deduplicate_edges to recompute the line-
            # insensitive key from the rewritten endpoints.
            edge.edge_key = None
    return len(dropped)


def split_within_file_stable_id_collisions(symbols: list[Symbol]) -> int:
    """ADR-0035 §3 SITE occurrence-indexing: disambiguate within-file collisions.

    Within one file, two emitted Symbols sharing a ``stable_id`` are distinct code
    SITES (repeated SQL/HTTP call sites, repeated markdown links, manifest
    script entries, …). The producers do not populate an
    occurrence index, so they collide until this pass. It groups by
    ``(path, stable_id)`` and, for each colliding group, re-mints the 2nd-and-later
    members (ordered deterministically by span/id) with a ``:occ:<n>`` suffix
    re-hash — the 1st keeps the original id. Line numbers stay OUT of identity
    (§3); the occurrence ordinal goes in. Returns the count of re-minted ids.

    Per ADR-0035 §6 the occurrence-disambiguation slot is reserved so this needs
    no scheme bump; only the colliding symbols' values change. The re-mint
    hashes the id's digest (:func:`stable_id_hash_input`) and keeps its
    scheme: a SCIP-arm id is re-minted with the SCIP label. LOGICAL stand-ins are already collapsed by
    :func:`dedup_logical_synthetic_identities` (run first), so they present no
    within-file collision here. Pathless / null-stable_id Symbols are out of
    scope (this is the in-a-file guarantee).
    """
    groups: dict[tuple[str, str], list[Symbol]] = {}
    for sym in symbols:
        if sym.stable_id is None or not sym.path:
            continue
        groups.setdefault((sym.path, sym.stable_id), []).append(sym)
    reminted = 0
    for (_path, shared_id), group in groups.items():
        if len(group) < 2:
            continue
        mint = (
            mint_scip_stable_id
            if shared_id.startswith(SCIP_STABLE_ID_PREFIX)
            else _short_sha256
        )
        for occurrence, sym in enumerate(sorted(group, key=_occurrence_sort_key)):
            if occurrence == 0:
                continue
            sym.stable_id = mint(f"{stable_id_hash_input(shared_id)}:occ:{occurrence}")
            reminted += 1
    return reminted


def _is_route_for_widening(sym: Symbol) -> bool:
    """Identify LOGICAL ``route`` Symbols whose file-blind id needs the file fold.

    Route stand-ins are emitted across analyzers/linkers with three non-uniform
    markers (no single one covers every ``make_route_stable_id`` producer): the ``make_symbol_id`` kind suffix
    ``:route`` / ``:route_mount``; ``meta["framework_role"]`` ==
    ``"route"`` / ``"route_mount"``; or a ``meta`` carrying both ``route_path``
    and ``http_method`` (the synthesized per-route handler ``function`` nodes,
    which use a ``:function`` id suffix and set no framework_role). Their union
    covers every producer (py / go / js_ts / framework materializer / grpc). SITE
    ``call_site`` stand-ins are EXCLUDED — their file-identity fold happens at mint
    via :func:`make_site_stable_id` (WI-napoh), not here.
    """
    if sym.kind == "call_site":
        return False
    meta = sym.meta or {}
    if meta.get("framework_role") in ("route", "route_mount"):
        return True
    if meta.get("route_path") is not None and meta.get("http_method"):
        return True
    sid = sym.id or ""
    return ":" in sid and sid.rsplit(":", 1)[-1] in ("route", "route_mount")


def widen_route_stable_ids(symbols: list[Symbol]) -> int:
    """Fold file identity into LOGICAL ``route`` ids (ADR-0035 §3, WI-gokiv).

    :func:`make_route_stable_id` keys a route on ``route:{method}:{path}`` only —
    file-blind by the ADR-0035 §3 contract. Unwidened, the same ``(method,
    path)`` declared in different files (an express repo's many example apps) or
    different LANGUAGES (gin-Go and express-JS both minting ``route:GET:/``)
    would share one stable_id though the registrations are semantically
    distinct. Route stays LOGICAL *in spirit* (within-app dedup is owned
    structurally by the route materializer's ``seen_routes``, keyed on meta — not
    by stable_id), but the IDENTITY widens with the declaring file + language so
    cross-file / cross-language routes do not collide.

    This is a post-pass (mirroring :func:`split_within_file_stable_id_collisions`)
    rather than a per-producer change because the ``make_route_stable_id`` call
    sites carry the file path as an ABSOLUTE string at mint, whereas ``sym.path``
    is normalised to the repo-relative form only later (``all_analyzers``' path
    pass). Folding the *normalised* ``sym.path`` here is the single point that is
    both complete (no straggler producer) and location-independent (no absolute
    path baked into identity, which WI-bokab's location-independence guard
    forbids). Must run BEFORE :func:`split_within_file_stable_id_collisions`
    so two same-route declarations in one file (now sharing the folded id) get the
    ``:occ:<n>`` ordinal. Returns the count of re-minted ids.
    """
    widened = 0
    for sym in symbols:
        if sym.stable_id is None or not sym.path:
            continue
        if not _is_route_for_widening(sym):
            continue
        # host_language, not language: every route marker is a Class-B
        # stand-in with language None (WI-mupal); its declaring language is
        # discovery_language.
        sym.stable_id = _short_sha256(
            f"route_site:{sym.host_language or ''}:{normalize_path(sym.path)}"
            f":{stable_id_hash_input(sym.stable_id)}"
        )
        widened += 1
    return widened


def make_typed_stable_id(
    kind: str,
    normalized_signature: str,
    visibility: str = "",
    containing_stable_id: str = "",
    decorators: str = "",
    *,
    name: str,
    qualified_name: str,
    file_stable_id: str = "",
    is_async: bool = False,
) -> StableId:
    """Compute a typed-tier stable_id from a normalized signature.

    Formula (spec §6 typed tier, with the ADR-0035 §1 ``name`` / ``qualified_name``
    slots)::

        sha256({kind}:{normalized_signature}:{visibility}:{decorators}
               :{containing_stable_id}:{name}:{qualified_name}[:async])

    Every slot but ``containing_stable_id`` enters the hash :func:`layout_free`:
    layout is not an input, so reflowing a signature, a scope label (a Swift
    extension's ``where`` clause, a Rust ``impl`` header) or a name moves no
    id. The analyzers' displayed texts keep their layout; only the hash
    input drops it.

    The typed tier is preferred when type information is available (e.g. Java,
    C#, Kotlin, TypeScript, Dart, Go, Python with annotations).  It produces
    higher-quality identity than the untyped tier because it captures the full
    interface shape including parameter and return types.

    ``name`` and ``qualified_name`` are MANDATORY keyword args (ADR-0035 §1 WI-zitod):
    without them two distinct-named symbols with the same normalized signature,
    visibility, decorators, and container collapse to one id. ``qualified_name`` carries the full enclosing scope chain — the same
    role it plays in :func:`assemble_stable_id`. They have no default so a producer that
    forgets them fails loudly rather than silently collapsing ids.

    The ``decorators`` slot holds what the producer passes, and a producer
    passes what tells two declarations apart in its language: Python a
    ``def``'s decorator names (``@staticmethod``, ``@lru_cache``), Swift and
    JS/TS the ``static`` of a type member.  A producer that passes nothing
    hashes nothing: the Java analyzer passes no annotation, so ``@Override``
    or ``@Deprecated`` on a method moves no id (no two Java declarations
    differ by an annotation alone, and hashing them would move an id when
    ``@Override`` is added; the spec lists it under the facts left out of
    the hash by decision).

    Args:
        kind: Symbol kind (``"function"``, ``"method"``, ``"class"``).
        normalized_signature: Output of a ``normalize_*_signature()`` function
            (e.g. ``"(String,int)User"``).  Must already be normalized.
        visibility: Access modifier (``"public"``, ``"private"``, ``"protected"``).
            Empty string for languages without access modifiers (Python, Go).
        containing_stable_id: Stable ID of the enclosing scope (class or
            module).  Empty string for top-level definitions.
        decorators: Sorted, comma-joined decorator/annotation names (e.g.
            ``"Override,Test"``).  Empty string when no decorators are present.
        name: Symbol's local name (mandatory; the WI-zitod disambiguator).
        qualified_name: Full scope-qualified name (mandatory; carries the scope chain).
        file_stable_id: File-identity anchor (WI-bokab). When ``containing_stable_id``
            is empty (the tree-sitter producers carry scope in ``qualified_name`` rather
            than threading an enclosing-scope id), this value is folded into the
            ``containing_stable_id`` slot so same-``(kind, name, qualified_name)`` symbols
            in different files hash distinctly — mirroring py.py's ``file_containing_id``
            (ADR-0035 §1/§4). Produce it via :meth:`TreeSitterAnalyzer._file_anchor`. An
            explicit non-empty ``containing_stable_id`` always wins.
        is_async: True for an async (Kotlin: ``suspend``) declaration; appends
            ``:async`` to the hash input, as in :func:`assemble_stable_id`. Read
            it from the node with :func:`declares_async`.

    Returns:
        Stable ID in ``hgstableid<N>:{16-hex-chars}`` format.
    """
    # Fold the declaring file's identity for file-resident symbols that don't
    # already carry an enclosing scope (WI-bokab). Tree-sitter producers do not
    # pass a real containing_stable_id. Either enters the hash through
    # stable_id_hash_input (its digest, not its label).
    if not containing_stable_id and file_stable_id:
        containing_stable_id = file_stable_id
    # Layout is not an input (WI-kumoh): every text slot is hashed through
    # layout_free, so a reformatted declaration keeps its id.
    sig = (
        f"{kind}:{layout_free(normalized_signature, separators=True)}:{layout_free(visibility)}"
        f":{layout_free(decorators)}:{stable_id_hash_input(containing_stable_id)}"
        f":{layout_free(name)}:{layout_free(qualified_name)}"
        f"{_ASYNC_SUFFIX if is_async else ''}"
    )
    return _short_sha256(sig)


_VISIBILITY_MODIFIERS = frozenset({"public", "private", "protected", "internal"})

# Modifiers that denote externally-reachable / public-API symbols across
# languages (WI-zimum).
#
# - ``public``:     Java, C#, Kotlin, Scala, Groovy, TypeScript class members
# - ``exported``:   Go naming-convention synthetic modifier (see
#                   ``_go_visibility_modifiers`` — identifiers starting with
#                   an uppercase letter get this tag)
# - ``pub`` and ``pub(...)``:
#                   Rust. The full ``pub(crate)`` / ``pub(super)`` /
#                   ``pub(in path)`` forms all count as "exported" for the
#                   dead-code seed set because they are reachable from at
#                   least one external module — they are public relative to
#                   the file they are defined in, which is what the dead-code
#                   seed set cares about.
_EXPORTED_MODIFIERS_EXACT = frozenset({"public", "exported", "pub"})


def visibility_from_modifiers(modifiers: list[str] | None) -> str:
    """Extract the visibility modifier from a list of modifiers.

    Returns the first visibility keyword found (``"public"``, ``"private"``,
    ``"protected"``, ``"internal"``), or an empty string if none is present.
    Languages without visibility modifiers (Python, Go) will have empty
    modifier lists or lists without visibility keywords.
    """
    if not modifiers:
        return ""
    for m in modifiers:
        if m in _VISIBILITY_MODIFIERS:
            return m
    return ""


def is_exported_from_modifiers(modifiers: list[str] | None) -> bool:
    """Return True if *modifiers* denotes an externally-reachable symbol.

    Recognises the cross-language set from `_EXPORTED_MODIFIERS_EXACT` plus
    Rust's qualified ``pub(...)`` forms (``pub(crate)``, ``pub(super)``,
    ``pub(in ::path)``). A symbol is considered "exported" for the dead-code
    seed set (WI-zimum) when ANY of its modifiers match.

    Languages without visibility modifiers pass an empty list and this
    returns False — the per-language analyzer is expected to set the
    ``Symbol.is_exported`` field directly when it has its own rule
    (e.g. Python ``__all__``, TypeScript top-level ``export``).
    """
    if not modifiers:
        return False
    for m in modifiers:
        if m in _EXPORTED_MODIFIERS_EXACT:
            return True
        # Rust qualified pub(crate) / pub(super) / pub(in ...)
        if m.startswith("pub("):
            return True
    return False


# ---------------------------------------------------------------------------
# Doc comment extraction
# ---------------------------------------------------------------------------

_DOC_COMMENT_TYPES = frozenset({
    "comment",
    "block_comment",
    "line_comment",
    "multiline_comment",
})

# A block comment's opener and closer, by the first two characters of the
# comment's own text. What follows the opener on its line (``*`` or ``!`` of a
# doc comment, ``|`` of a Haddock or Elm one) belongs to the opener.
_BLOCK_COMMENTS = {
    "/*": (_re.compile(r"^/\*+!?"), _re.compile(r"\*+/\s*$")),
    "{-": (_re.compile(r"^\{-+\|?"), _re.compile(r"-+\}\s*$")),
    "(*": (_re.compile(r"^\(\*+"), _re.compile(r"\*+\)\s*$")),
    "<!": (_re.compile(r"^<!--+"), _re.compile(r"--+>\s*$")),
}
# A continuation line of a ``/* ... */`` block conventionally starts with a
# star of its own.
_BLOCK_CONTINUATION_RE = _re.compile(r"^\s*\*+(?!/)\s?")
# The characters a line comment opens with, in any of the languages analysed:
# ``//`` ``///`` ``//!`` ``#`` ``##`` ``--`` ``;`` ``;;`` ``%`` ``%%`` ``!``.
_LINE_MARKER_CHARS = "/#-;%!"

# Tag lines to skip (Javadoc @param, @returns, etc.)
_DOC_TAG_RE = _re.compile(r"^\s*@\w+")
# A line that is about the file and its tooling, not about the declaration
# under it: an editor modeline, an encoding declaration, a licence header.
_FILE_HEADER_RE = _re.compile(
    r"^(?:-\*-.*-\*-$|(?:vim?|ex):\s|coding[:=]"
    r"|SPDX-License-Identifier\b|Copyright\b|\(c\)\s|\u00a9)",
    _re.IGNORECASE,
)
# A word of running text. A usage line has none after the name: what follows
# is placeholders (``DOTPATH``, ``<file>``, ``[-v]``, ``$1``, ``(a, b)``).
_LOWERCASE_WORD_RE = _re.compile(r"[a-z]{3,}")
_PLACEHOLDER_RE = _re.compile(r"<[^>]*>|\[[^\]]*\]|\([^)]*\)|\{[^}]*\}|\$\w+")


def _comment_text_lines(raw: str) -> list[str]:
    """The lines of one comment node with its own markers removed.

    The markers are read from the comment, not from a list of languages: a
    comment that opens with a block opener is closed by the matching closer,
    and any other comment is a line comment whose marker is the run of
    marker characters it starts with (plus ``!`` after ``//``, Rust's inner
    doc form). Every line of the node is stripped of that same marker, so
    ``--`` is a marker in a ``--`` comment and text in a ``#`` one.
    """
    stripped = raw.strip()
    block = _BLOCK_COMMENTS.get(stripped[:2])
    if block is not None:
        opener, closer = block
        body = closer.sub("", opener.sub("", stripped, count=1), count=1)
        return [_BLOCK_CONTINUATION_RE.sub("", line).strip() for line in body.split("\n")]
    char = stripped[:1]
    if char not in _LINE_MARKER_CHARS or not char:
        return [line.strip() for line in stripped.split("\n")]
    marker = _re.compile(rf"^\s*{_re.escape(char)}+!?\s?")
    return [marker.sub("", line, count=1).strip() for line in stripped.split("\n")]


def _is_usage_line(line: str, name: str) -> bool:
    """Whether ``line`` only restates the declaration: its name, then
    nothing but argument placeholders."""
    head, _, rest = line.partition(" ")
    if "(" in head:
        head, _, tail = head.partition("(")
        rest = f"({tail} {rest}"
    return head.rstrip(":") == name and not _LOWERCASE_WORD_RE.search(
        _PLACEHOLDER_RE.sub(" ", rest))


def extract_doc_comment(
    node: "tree_sitter.Node",
    source: bytes,
    max_len: int = 80,
    name: str | None = None,
) -> str | None:
    """Extract first-line summary of the doc comment preceding a declaration node.

    Walks backwards through prev_named_sibling collecting consecutive comment
    nodes with no blank-line gap, removes each comment's own markers
    (:func:`_comment_text_lines`) and returns the first line that documents
    the declaration, truncated to *max_len*.

    Which lines document a declaration is decided on the text left after the
    markers are gone, so the rule is the same for every comment syntax:

    - A line with no letter says nothing: a ruled line of dashes or stars, a
      box corner, a block opener standing alone on its line.
    - A tag line (``@param``) describes a part, not the whole.
    - A shebang (``#!`` on the file's first line), an editor modeline, an
      encoding declaration and a licence or copyright line are about the
      file. They are reached when the declaration is the first thing in it.
    - A line that only restates the declaration (``json_field DOTPATH``,
      given *name*) is passed over when a describing line follows, and is
      the summary when none does.

    A comment with no documenting line gives ``None``: no summary is better
    than a row of dashes printed as what a function does.
    """
    return _doc_comment_from(getattr(node, "prev_named_sibling", None), source, max_len, name)


def _doc_comment_from(
    prev: "tree_sitter.Node | None", source: bytes, max_len: int, name: str | None,
) -> str | None:
    """:func:`extract_doc_comment` of the declaration whose previous named
    sibling is ``prev``."""
    # Collect comment nodes walking backwards from the declaration
    comment_nodes: list["tree_sitter.Node"] = []
    while prev is not None and prev.type in _DOC_COMMENT_TYPES:
        # Stop on blank-line gap (more than 1 line between consecutive nodes)
        if comment_nodes:
            last_collected = comment_nodes[-1]
            if last_collected.start_point[0] - prev.end_point[0] > 1:
                break
        comment_nodes.append(prev)
        prev = prev.prev_named_sibling

    if not comment_nodes:
        return None

    # Reverse so we process top-to-bottom
    comment_nodes.reverse()

    usage_line: str | None = None
    for cnode in comment_nodes:
        raw = source[cnode.start_byte:cnode.end_byte].decode("utf-8", errors="replace")
        if cnode.start_point[0] == 0 and raw.startswith("#!"):
            raw = raw.partition("\n")[2]
        for line in _comment_text_lines(raw):
            if (not any(ch.isalpha() for ch in line) or _DOC_TAG_RE.match(line)
                    or _FILE_HEADER_RE.match(line)):
                continue
            if name and usage_line is None and _is_usage_line(line, name):
                usage_line = line
                continue
            return _truncate_summary(line, max_len)

    return _truncate_summary(usage_line, max_len) if usage_line else None


def _truncate_summary(line: str, max_len: int) -> str:
    return line if len(line) <= max_len else line[: max_len - 1] + "\u2026"


def populate_docstrings_from_tree(
    root_node: "tree_sitter.Node",
    source: bytes,
    symbols: list[Symbol],
) -> None:
    """Populate docstrings for symbols by finding their tree-sitter nodes via position.

    For each symbol that lacks a docstring, uses the symbol's span to locate
    the corresponding tree-sitter node via ``named_descendant_for_point_range``,
    then extracts the doc comment preceding that node.

    This enables docstring extraction for analyzers that don't populate
    ``node_for_symbol`` — the span's start position is enough to reverse-lookup
    the declaration node, since all analyzers set ``start_col`` from
    ``node.start_point[1]``.

    When the lookup returns a container node (e.g. a class body) rather than
    the declaration itself, drills down through named children that start at
    the target position until the actual declaration node is found.  This
    handles languages like Scala, Groovy, Ruby, and Elixir where the tree
    structure nests declarations inside body nodes.

    A symbol a macro call expands to (meta ``expanded_from_macro``) gets
    none: its span is the call's, and the comment before the call, or the
    declaration the lookup drills to, belongs to something else.
    """
    root: Optional["tree_sitter.Node"] = None  # the tree's root, found when first needed
    positions: dict[int, dict[int, int]] = {}
    for sym in symbols:
        if sym.docstring is not None or sym.span is None:
            continue
        if (sym.meta or {}).get("expanded_from_macro"):
            continue  # its span is the macro call's: a comment there is not its own
        start = (sym.span.start_line - 1, sym.span.start_col)
        node = root_node.named_descendant_for_point_range(start, start)
        if node is None:
            continue
        # Drill down: when the lookup returns a container node (e.g.
        # template_body in Scala) instead of the declaration itself,
        # find the named child whose start point matches the target.
        while True:
            refined = None
            for child in node.named_children:
                if child.start_point == start:
                    refined = child
                    break
            if refined is None:
                break
            node = refined
        # Walk up: when drill-down lands on a leaf (e.g. primitive_type
        # in C/C++), walk up through ancestors on the same line to find
        # the declaration node whose prev_named_sibling is a comment.
        # The ancestors come from one walk down and each previous sibling
        # from its parent's children: both are a walk from the root when
        # asked of the node, and a one-line nest climbs its whole depth.
        if root is None:
            root = root_node
            while (above := root.parent) is not None:
                root = above
        candidate = node
        for parent in [*tree_ancestors(root, node), None]:
            doc = _doc_comment_from(
                _previous_named(candidate, parent, positions), source, 80, sym.name)
            if doc is not None:
                sym.docstring = doc
                break
            if parent is None or parent.start_point[0] != start[0]:
                break
            candidate = parent


def _previous_named(
    node: "tree_sitter.Node",
    parent: "tree_sitter.Node | None",
    positions: dict[int, dict[int, int]],
) -> "tree_sitter.Node | None":
    """``node.prev_named_sibling``, read from ``parent``'s named children
    (``positions`` keeps where each child of an asked parent stands)."""
    if parent is None:
        return None
    where = positions.get(parent.id)
    named = parent.named_children
    if where is None:
        where = positions[parent.id] = {child.id: i for i, child in enumerate(named)}
    index = where.get(node.id)
    if index is None:  # pragma: no cover - a node is among its parent's children
        return node.prev_named_sibling
    return named[index - 1] if index > 0 else None


# ---------------------------------------------------------------------------
# Signature normalization utilities (spec §6 typed tier)
# ---------------------------------------------------------------------------


def strip_at_last_dot(type_name: str) -> str:
    """Cut a type at the last dot of its text before the first ``<`` (or ``[``).

    ``a.b.C<x.Y>`` -> ``C<x.Y>``, but also ``(Int, A.B)`` -> ``B)``: the cut is
    blind to what it cuts through. :func:`strip_fqn_prefix` makes this cut and
    keeps it only when it removed a qualifier. Go (``_go_fqn_cut_is_deliberate``,
    ``_go_cut_type``, ``_go_type``) and Dart (``_dart_type_is_kept``) call it
    directly: each writes its own rule for when a cut is deliberate (Go: a
    tuple element's name and pointer stars may go with the qualifier; Dart: a
    library prefix only), and those languages' hashed texts depend on
    exactly this cut, so changing it would move their ids.
    """
    if "<" in type_name:
        base, rest = type_name.split("<", 1)
        return strip_at_last_dot(base) + "<" + rest
    if "[" in type_name:
        # Go/Scala square-bracket generics
        base, rest = type_name.split("[", 1)
        return strip_at_last_dot(base) + "[" + rest
    if "." in type_name:
        return type_name.rsplit(".", 1)[-1]
    return type_name


_SIG_IDENT = r"(?:[^\W\d]|\$)[\w$]*"
#: What a qualifier cut may remove: dotted (or C# ``alias::``) identifiers.
_QUALIFIER_CUT_RE = _re.compile(rf"(?:{_SIG_IDENT}(?:\.|::))+")
#: What a qualifier cut must leave: a text that starts with a type name, maybe
#: annotated (Java's ``java.lang.@A String`` cuts to ``@A String``).
_TYPE_NAME_HEAD_RE = _re.compile(rf"(?:@[\w$.]+(?:\([^()]*\))?\s*)*(?P<name>{_SIG_IDENT})")


def strip_fqn_prefix(type_name: str, *, keep_type_path: bool = False) -> str:
    """Strip the qualifier from the head of a type, keeping its simple name.

    ``java.lang.String`` -> ``String``, ``System.Collections.Generic.List`` ->
    ``List``, ``java.util.List<java.lang.String>`` -> ``List<java.lang.String>``
    (generic arguments are kept as written), ``pkg.Foo?`` -> ``Foo?``.

    Only a qualifier is cut: the cut is made by :func:`strip_at_last_dot` (the
    last dot before the first ``<`` or ``[``) when what it removes is a run of dotted
    identifiers and what it leaves starts with a type name. Any other cut goes
    through a type, so such a type is returned as written: a tuple
    (``(Int, A.B)``, which the bare cut leaves as ``B)``), a function type
    (``(A) -> B.C``, cut to ``C``, its parameters swallowed), an annotated or
    keyword-prefixed type (``@Ann a.B``, ``ref Foo.Bar``, ``suspend (a.B) ->
    C``), a receiver function type (``String.() -> Unit``).

    ``keep_type_path`` (Java, Kotlin, Scala, Groovy): the cut keeps the
    enclosing types of a nested type, the segments from the first one that
    starts with an upper-case letter (``java.util.Map.Entry`` -> ``Map.Entry``,
    so ``Map.Entry`` and ``Other.Entry`` stay two types; ``java.lang.String``
    -> ``String`` as without it), and a Scala singleton type (``x.type``) is kept
    whole. Those languages' packages start with a lower-case letter by
    convention; in C# and Swift a namespace or module does not, so there a
    nested type is still cut to its last segment.
    """
    cut = strip_at_last_dot(type_name)
    if cut == type_name:
        return cut
    removed = type_name[: len(type_name) - len(cut)]
    head = _TYPE_NAME_HEAD_RE.match(cut)
    if _QUALIFIER_CUT_RE.fullmatch(removed) is None or head is None:
        return type_name
    if keep_type_path:
        if cut == "type":
            return type_name
        segments = removed.split(".")[:-1]
        for index, segment in enumerate(segments):
            if segment[:1].isupper():
                return ".".join(segments[index:]) + "." + cut
    return cut


def normalize_generic_params(
    text: str,
    type_params: list[str],
) -> str:
    """Replace declared type parameter names with positional markers.

    ``T, U`` -> ``$0, $1`` within the given text. Only a whole name that
    exactly matches a declared type parameter is replaced, whatever its case
    (Scala's ``[a]``, Kotlin's ``<reified T>``'s ``T``), and not one written
    after a ``.`` (``Outer.T`` names a member type, not the parameter);
    concrete type names like ``String`` or ``Integer`` are untouched.

    Args:
        text: The signature text to transform.
        type_params: Ordered list of declared type parameter names
            (e.g., ``["T", "U", "V"]``).

    Returns:
        Transformed text with type params replaced by positional markers.
    """
    if not type_params:
        return text
    mapping: dict[str, str] = {}
    for i, tp in enumerate(type_params):
        mapping.setdefault(tp, f"${i}")
    names = "|".join(_re.escape(n) for n in sorted(mapping, key=len, reverse=True))
    pattern = _re.compile(rf"(?<![\w$.])({names})(?![\w$])")
    return pattern.sub(lambda m: mapping[m.group(1)], text)


#: Node types of a declaration's own type-parameter clause (Java, Groovy,
#: Kotlin, Scala and Swift ``type_parameters``; C# ``type_parameter_list``) and
#: of its constraint clauses (Kotlin and Swift ``type_constraints``, C#
#: ``type_parameter_constraints_clause``), in the grammars that spell them so.
_TYPE_PARAMETER_CLAUSE_NODES = frozenset({"type_parameters", "type_parameter_list"})
_TYPE_CONSTRAINT_CLAUSE_NODES = frozenset({"type_constraints", "type_parameter_constraints_clause"})
_TYPE_PARAMETER_NAME_NODES = frozenset({"identifier", "type_identifier", "simple_identifier"})


def _type_parameter_names(clause: "tree_sitter.Node", source: bytes) -> list[str]:
    """The names a type-parameter clause declares, in order.

    Each ``type_parameter`` child declares the first name among its own
    children (an annotation, a variance or ``reified`` modifier, a Swift
    ``each`` or a bound is a separate node; Swift's ``name`` field is the
    BOUND, so it is not read). Scala's clause has no ``type_parameter``
    nodes: its names are the children in its ``name`` field.
    """
    names: list[str] = []
    for index, child in enumerate(clause.children):
        if child.type == "type_parameter":
            for grandchild in child.children:
                if grandchild.type in _TYPE_PARAMETER_NAME_NODES:
                    names.append(node_text(grandchild, source))
                    break
        elif clause.field_name_for_child(index) == "name":
            names.append(node_text(child, source))
    return names


def declared_type_parameters(
    decl: "tree_sitter.Node",
    source: bytes,
    clause_text: Callable[["tree_sitter.Node", bytes], str] = node_text,
) -> tuple[list[str], str]:
    """A declaration's own type parameters and its clause, renamed by position.

    Returns ``(names, clause)``: the names its type-parameter clause declares,
    in order, and the text of that clause and of its constraint clauses
    (Kotlin / Swift / C# ``where``), whitespace-collapsed, in source order,
    each name written as its position (``<T extends Comparable<T>>`` ->
    ``<$0 extends Comparable<$0>>``) and every other name through the file's
    imports (:func:`canonical_type_names`). ``([], "")`` when the declaration
    has none. Only the declaration's own children are read: a class's or an
    extension's clause is not the declaration's (WI-bubak).

    ``clause_text`` reads the type-parameter clause's text: a language whose
    hashed text differs from the displayed one passes its own (TypeScript
    writes a type parameter's default as its presence, as it does a value
    parameter's; WI-pumut). The default reads it as written.
    """
    names: list[str] = []
    texts: list[str] = []
    for child in decl.children:
        if child.type in _TYPE_PARAMETER_CLAUSE_NODES:
            names.extend(_type_parameter_names(child, source))
            texts.append(" ".join(clause_text(child, source).split()))
        elif child.type in _TYPE_CONSTRAINT_CLAUSE_NODES:
            texts.append(" ".join(node_text(child, source).split()))
    clause = canonical_type_names(" ".join(texts), skip=names)
    return names, normalize_generic_params(clause, names)


def normalize_with_type_parameters(
    normalize: Callable[..., Optional[str]],
    signature: Optional[str],
    decl: "tree_sitter.Node",
    source: bytes,
    *,
    clause_text: Callable[["tree_sitter.Node", bytes], str] = node_text,
    **kwargs: Any,
) -> Optional[str]:
    """Normalize ``signature`` with ``decl``'s own type-parameter clause hashed.

    The language normalizer gets the declared names as ``type_params`` (so a
    type parameter is written as its position in the signature, ``$0``), and
    the positional clause of :func:`declared_type_parameters` is written in
    front of its result: ``<T extends Number> void f(T x)`` hashes
    ``<$0 extends Number>($0)``. Two overloads that differ only in a bound, a
    ``where`` constraint or the number of type parameters hash apart, and
    renaming a type parameter moves no id. A declaration without a clause
    gets exactly the normalizer's result, so its id does not move.
    ``clause_text``: as for :func:`declared_type_parameters`.
    """
    names, clause = declared_type_parameters(decl, source, clause_text)
    normalized = normalize(signature, names or None, **kwargs)
    if normalized is None or not clause:
        return normalized
    return clause + normalized


#: Characters that open a string literal in a signature text, by default.
#: Rust (lifetimes ``'a``) and Scala (symbol literals ``'s``) pass ``'"'`` or
#: ``'"`'`` instead: there a ``'`` opens no string.
SIGNATURE_QUOTES = "\"'`"

_CLOSER_OF = {"(": ")", "[": "]", "{": "}", "<": ">"}


def _string_end(text: str, start: int, quotes: str) -> int:
    """Index of the quote closing the string literal opened at ``start``, or
    the last index when it is not closed. A ``\\`` escapes the next character
    in a ``"`` or ``'`` string; a backtick string has no escapes."""
    quote = text[start]
    i = start + 1
    while i < len(text):
        if text[i] == "\\" and quote != "`":
            i += 2
            continue
        if text[i] == quote:
            return i
        i += 1
    return len(text) - 1


def _opens_type_arguments(text: str, i: int) -> bool:
    """Whether the ``<`` at ``text[i]`` opens a type-argument list (see
    :func:`split_params_top_level`)."""
    prev = text[i - 1] if i else ""
    if prev.isalnum() or prev in "_$*]":
        return True
    before = text[:i].rstrip()
    after = text[i + 1:i + 2]
    return (not before or before[-1] in ":(,=|&") and (after.isalpha() or after in "_$")


def split_params_top_level(params_str: str, *, quotes: str = SIGNATURE_QUOTES) -> list[str]:
    """Split a parameter list at its top-level commas.

    ``"Map<String, Integer>, int"`` -> ``["Map<String, Integer>", "int"]``.
    Leading/trailing whitespace on each part is stripped.

    A comma is top-level outside every ``()``, ``[]``, ``{}`` and ``<>`` pair
    and outside a string literal (opened by a character of ``quotes``). A
    closer ends only the bracket it matches, so the ``>`` of ``->`` or ``=>``
    and a comparison's ``>`` end nothing, and an unmatched closer is text.

    A ``<`` opens a type-argument list (:func:`_opens_type_arguments`) right
    after a name character (``List<``), a ``*`` or a ``]`` (C#'s
    ``delegate*<int, void>`` and ``delegate* unmanaged[Cdecl]<int, void>``),
    and where a type starts, after ``:``, ``(``, ``,``, ``=``, ``|`` or ``&``
    and before a name (TypeScript's generic function type
    ``f: <T, U>(a: T) => U``). So Go's ``<-chan`` and a comparison ``a < b``
    open none; one that does open and is never closed (``f(a<b, c)``)
    closes with the bracket around it. An empty part between two commas is
    kept and an empty last part is not. A ``{`` that starts a parameter is a
    group bracket (Dart's ``{int a, int b}`` named parameters), whose commas
    still split: only a brace inside a parameter (``opts: {a: A, b: B}``)
    holds its commas.

    The naive split (every ``<`` opens, every closer closes, braces and
    strings are text) cuts ``a: ((Int) -> Int, (Int) -> Int)`` at its inner
    comma, loses ``b:`` from ``opts: {a: A, b: B}``, and leaves a Scala
    implicit clause holding ``<:<`` unsplit, hashing its parameter names.
    """
    parts: list[str] = []
    stack: list[str] = []
    start = 0
    i = 0
    while i < len(params_str):
        ch = params_str[i]
        prev = params_str[i - 1] if i else ""
        if ch in quotes:
            i = _string_end(params_str, i, quotes)
        elif ch == "{" and not stack and not params_str[start:i].strip():
            pass  # a group bracket: its commas split
        elif ch in "([{" or (ch == "<" and _opens_type_arguments(params_str, i)):
            stack.append(ch)
        elif ch == ">" and stack and stack[-1] == "<" and prev not in "-=":
            stack.pop()
        elif ch in ")]}" and ch in (_CLOSER_OF[o] for o in stack):
            # A ``<`` still open here was a comparison (``f(a<b, c)``): it
            # closes with the bracket around it.
            while stack[-1] == "<" and _CLOSER_OF[stack[-1]] != ch:
                stack.pop()
            if _CLOSER_OF[stack[-1]] == ch:
                stack.pop()
        elif ch == "," and not stack:
            parts.append(params_str[start:i].strip())
            start = i + 1
        i += 1
    tail = params_str[start:].strip()
    return [*parts, tail] if tail else parts


# ---------------------------------------------------------------------------
# Type names written through the file's imports (WI-palus)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FileTypeNames:
    """What one file's imports make a type name mean, for a typed stable id.

    One type has several spellings in one file: ``String`` and
    ``java.lang.String``, ``Callable`` (imported) and
    ``java.util.concurrent.Callable``, Rust's ``fmt::Display`` (``use
    std::fmt``) and ``std::fmt::Display``. Hashed as written, a type inside
    a compound type (a generic argument, a function type, a tuple, an array)
    would make two spellings of one declaration hash apart, so a name is
    rewritten through the file's imports, with local information only, and
    both spellings hash alike.

    :meth:`canonical` reads every name chain of a type text (identifiers
    joined by :attr:`separator`) and writes it as:

    - a chain whose first name the file BINDS by an import (``bound``, the
      bound name -> the path it names; an alias binds its alias) -> that path
      and the rest of the chain: ``Callable`` -> ``java.util.concurrent.Callable``,
      ``fmt::Display`` -> ``std::fmt::Display``;
    - then, a path that is a qualified spelling of a type the language imports
      into every file (``defaults``, spelling -> simple name:
      ``java.lang.String`` -> ``String``) -> that simple name, so a default
      type is hashed by the name it is written with everywhere and only its
      rarer qualified spelling is rewritten. This is the one place the rule does not
      write a full path: the default imports are the same for every file, so
      the simple name names the same type in every file that does not declare
      its own, and writing the full path instead would move every id whose
      type mentions ``String`` without telling any two types apart;
    - any other chain as written: a name the file does not import, or one a
      star / glob import brings in (it names no type), or one the file
      declares itself (:attr:`declared`: a local declaration shadows an
      import), or a type parameter (``skip``).

    So distinct types stay distinct: ``a.Foo`` and ``b.Foo`` are two paths,
    and a name imported from two places in one file is bound to neither
    (:func:`file_type_names`). Reordering imports or adding one that changes
    no name's meaning changes no text.

    A chain right after a ``.``, ``#``, ``'`` or ``:`` (a member, a Scala type
    projection, a Rust lifetime) or right before a label's ``:`` (``a: T`` in
    a TypeScript object type) is not a type name and is left alone, and so is
    a string literal (opened by a character of :attr:`quotes`).

    A chain written after :attr:`root`, the language's name for its root
    namespace (C#'s ``global::``), is resolved from that root: no import binds
    it, and a default does, so ``global::System.String`` is the default
    ``System.String``; any other one is kept as written, the root included,
    unless :attr:`root_optional` (Rust): then a rooted chain whose head the
    file neither declares nor binds to another path is written without the
    root (``::std::fmt::Display`` is ``std::fmt::Display``). A root right
    after ``>``, ``)`` or ``]`` is a qualified path's ``::``, no root.
    Without :attr:`labels` (Swift) a name before ``:`` is a type like any
    other: Swift's ``[K: V]`` is a dictionary whose key is a type.
    """

    #: A name the file binds by an import -> the path it names.
    bound: Dict[str, str]
    #: A qualified spelling of a default-imported type -> its simple name.
    defaults: Dict[str, str] = field(default_factory=dict)
    #: The type names the file declares (they shadow imports and defaults).
    declared: frozenset[str] = frozenset()
    separator: str = "."  # axis: bounded-enum
    quotes: str = SIGNATURE_QUOTES  # axis: bounded-enum
    #: The prefix naming the root namespace (C# ``global::``), or none.
    root: str = ""  # axis: bounded-enum
    #: Whether a name right before ``:`` is a label (not a type name).
    labels: bool = True
    #: Whether the root may be left out where the file does not shadow the head.
    root_optional: bool = False

    def canonical(
        self, text: str, *, skip: Container[str] = (), keep_head: bool = False,
    ) -> str:
        """``text`` with each name chain written through the imports.

        ``skip``: names left alone (the declaration's type parameters).
        ``keep_head``: the head type name (after any annotations) is left
        alone: a normalizer that already cut the head's qualifier
        (:func:`strip_fqn_prefix`) hashes the head by its simple name, which
        this rule does not change. That strip cuts only a dotted qualifier, so
        a ``::`` language's head (Rust) is written through the imports anyway.
        """
        if not (self.bound or self.defaults or self.root_optional) or not text:
            return text
        head = -1
        if keep_head and self.separator == ".":
            match = _TYPE_NAME_HEAD_RE.match(text)
            if match is not None:
                head = match.start("name")
        pattern = _chain_pattern(self.separator, self.quotes, self.root, self.labels)

        def rewrite(m: "_re.Match[str]") -> str:
            chain = m.group("chain")
            if chain is None or m.start() == head:
                return m.group(0)
            return self.resolve(chain, skip)

        return pattern.sub(rewrite, text)

    def resolve(self, chain: str, skip: Container[str] = ()) -> str:
        """One name chain written through the imports (see the class)."""
        sep = self.separator
        if self.root and chain.startswith(self.root):
            rest = chain[len(self.root):]
            head = rest.split(sep)[0]
            unshadowed = self.bound.get(head, head) == head and head not in self.declared
            return self._default(rest) or (rest if self.root_optional and unshadowed else chain)
        segments = chain.split(sep)
        if segments[0] in skip or segments[0] in self.declared:
            return chain
        path = self.bound.get(segments[0])
        full = chain if path is None else sep.join([path, *segments[1:]])
        return self._default(full) or full

    def _default(self, full: str) -> Optional[str]:
        """``full`` with its longest prefix that spells a default written as
        that default's simple name, or None when no prefix does."""
        sep = self.separator
        parts = full.split(sep)
        for k in range(len(parts), 1, -1):
            name = self.defaults.get(sep.join(parts[:k]))
            if name is not None and name not in self.declared:
                return sep.join([name, *parts[k:]])
        return None


@functools.lru_cache(maxsize=None)
def _chain_pattern(
    separator: str, quotes: str, root: str = "", labels: bool = True,
) -> "_re.Pattern[str]":
    """A string literal (group ``string``) or a name chain (group ``chain``),
    which may open with ``root``, and is not a label (before ``:``) when
    ``labels``.

    Cached with ``lru_cache`` rather than a module dict: a handful of
    separator/quote pairs exist, and the kept-work recorder accounts for
    functools caches itself (``kept_work_guard``).
    """
    strings = "|".join(
        rf"{_re.escape(q)}(?:\\.|[^{_re.escape(q)}\\])*{_re.escape(q)}" for q in quotes
    )
    sep = _re.escape(separator)
    rooted = f"(?:(?<![>)\\]]){_re.escape(root)})?" if root else ""
    chain = (
        rf"(?<![\w$.#':])(?P<chain>{rooted}{_SIG_IDENT}(?:{sep}{_SIG_IDENT})*)"
        rf"(?![\w$])" + (r"(?!\??:(?!:))" if labels else "")
    )
    return _re.compile(rf"(?P<string>{strings})|{chain}" if strings else chain)


def file_type_names(
    bindings: Iterable[tuple[str, str]],
    *,
    declared: Iterable[str] = (),
    defaults: Optional[Dict[str, str]] = None,
    separator: str = ".",
    quotes: str = SIGNATURE_QUOTES,
    root: str = "",
    labels: bool = True,
    root_optional: bool = False,
) -> FileTypeNames:
    """A file's :class:`FileTypeNames` from its import bindings.

    ``bindings`` are ``(bound name, path)`` pairs in any order: what each
    import binds (``import a.b.Foo`` -> ``("Foo", "a.b.Foo")``; an alias
    ``import a.b.Foo as Bar`` -> ``("Bar", "a.b.Foo")``). A name bound to two
    different paths in one file (two scopes' imports, a conditional import)
    is bound to neither: which one a use means is not decided by the file's
    text alone, and it stays as written. A name the file ``declared`` is
    never bound. ``defaults`` maps a qualified spelling of a type the
    language imports into every file to its simple name. ``root`` is the
    language's root-namespace prefix (:attr:`FileTypeNames.root`);
    ``labels``, whether its type texts have labels (:attr:`FileTypeNames.labels`);
    ``root_optional``, :attr:`FileTypeNames.root_optional`.
    """
    declared_names = frozenset(declared)
    bound: Dict[str, str] = {}
    ambiguous: set[str] = set()
    for name, path in bindings:
        if name in declared_names or not name or not path:
            continue
        if bound.get(name, path) != path:
            ambiguous.add(name)
        bound[name] = path
    for name in ambiguous:
        del bound[name]
    return FileTypeNames(
        bound=bound, defaults=dict(defaults or {}), declared=declared_names,
        separator=separator, quotes=quotes, root=root, labels=labels,
        root_optional=root_optional,
    )


_FILE_TYPE_NAMES: "ContextVar[Optional[FileTypeNames]]" = ContextVar(
    "hypergumbo_file_type_names", default=None)


@contextmanager
def resolving_type_names(names: Optional[FileTypeNames]) -> Iterator[None]:
    """Hash the types of the file being read through ``names`` (WI-palus).

    An analyzer wraps the code that mints one file's typed stable ids in this
    block; every hashed type text written inside it by the shared normalizers
    (:func:`canonical_type_names`) is then rewritten through the file's
    imports. Outside any block (``None``) every text is hashed as written.
    """
    token = _FILE_TYPE_NAMES.set(names)
    try:
        yield
    finally:
        _FILE_TYPE_NAMES.reset(token)


def current_type_names() -> Optional[FileTypeNames]:
    """The names of the file being read (:func:`resolving_type_names`), or
    None outside any block: for an analyzer whose rewrite is not a name chain
    (Go's ``interface{}``) and must know what the file declares."""
    return _FILE_TYPE_NAMES.get()


def canonical_type_names(
    text: str, *, skip: Container[str] = (), keep_head: bool = False,
) -> str:
    """``text`` written through the current file's imports
    (:meth:`FileTypeNames.canonical`), or as it is outside
    :func:`resolving_type_names`."""
    names = _FILE_TYPE_NAMES.get()
    if names is None:
        return text
    return names.canonical(text, skip=skip, keep_head=keep_head)


def _strip_governs_head(text: str, *, keep_type_path: bool) -> bool:
    """Whether :func:`strip_fqn_prefix` cuts the qualifier of ``text``'s head
    type name, had it one: it does for ``List<x.Y>`` and ``Foo | null``, and
    not for a receiver function type (``String.() -> Unit``), an annotated
    type or a union whose last qualified name is not the head's. Probed by
    qualifying the head with one segment and asking the strip."""
    match = _TYPE_NAME_HEAD_RE.match(text)
    if match is None:
        return False
    at = match.start("name")
    probe = f"{text[:at]}q.{text[at:]}"
    return strip_fqn_prefix(probe, keep_type_path=keep_type_path) != probe


def normalize_type(
    raw_type: str, type_params: list[str] | None = None, *, keep_type_path: bool = False,
    keep_qualifier: bool = False,
) -> str:
    """Apply FQN stripping, import canonicalization and generic-param
    normalization to a single type: the hashed text of one type.

    ``keep_qualifier`` (C#): no FQN strip, the type is hashed as written, each
    name through the file's imports (:func:`canonical_type_names`). Otherwise
    the head's qualifier is cut (:func:`strip_fqn_prefix`), so the head is
    hashed by its simple name (or its type path), and every other name is
    written through the imports; a head the strip does not govern
    (:func:`_strip_governs_head`) is written through them too.
    """
    if keep_qualifier:
        t = canonical_type_names(raw_type.strip(), skip=type_params or ())
    else:
        t = strip_fqn_prefix(raw_type.strip(), keep_type_path=keep_type_path)
        t = canonical_type_names(
            t, skip=type_params or (),
            keep_head=_strip_governs_head(t, keep_type_path=keep_type_path))
    if type_params:
        t = normalize_generic_params(t, type_params)
    return t


_normalize_type = normalize_type


def normalize_signature_types_first(
    signature: str | None,
    type_params: list[str] | None = None,
    *,
    skip_void_return: bool = True,
    return_sep: str = "",
    keep_type_path: bool = False,
    keep_qualifier: bool = False,
    quotes: str = SIGNATURE_QUOTES,
) -> str | None:
    """Normalize a signature where params are ``Type name`` (Java, C#, Dart, Groovy).

    Input format: ``(Type name, Type name) ReturnType``
    or with return_sep ``":"``: ``(Type name, Type name): ReturnType``
    Output format: ``(Type,Type)ReturnType``

    Strips parameter names, FQN prefixes, and normalizes generic type
    parameters by position.  Used by Java, C#, Dart, Groovy, Objective-C.
    ``keep_type_path`` and ``quotes`` are passed to :func:`strip_fqn_prefix`
    and to :func:`split_params_top_level` / :func:`find_matching_paren`.
    ``keep_qualifier`` (C#) skips the FQN strip: each type is hashed as
    written, its qualifier included (``A.B`` and ``C.B`` hash apart;
    WI-ririg), then through the file's names (:func:`normalize_type`).
    """
    if not signature:
        return None
    signature = without_comments(signature)  # a comment holds no , or : to split at

    # Split into params part and return type
    paren_close = find_matching_paren(signature, 0, quotes=quotes)
    if paren_close < 0:
        return None

    params_str = signature[1:paren_close]
    rest = signature[paren_close + 1:].strip()

    # Extract return type, stripping separator if present
    if return_sep and rest.startswith(return_sep):
        return_str = rest[len(return_sep):].strip()
    else:
        return_str = rest

    # Parse params: "Type name" → extract Type
    raw_params = split_params_top_level(params_str, quotes=quotes)
    types: list[str] = []
    for p in raw_params:
        p = p.strip()
        if not p:
            continue
        # Handle varargs: "Type... name"
        if "..." in p:
            p = p.replace("...", " ").strip()
        # Type comes first, name is last space-separated token
        # But type itself may have spaces (e.g., "unsigned int x" in C)
        # For most languages, split on last space
        parts = p.rsplit(None, 1)
        if len(parts) == 2:
            types.append(_normalize_type(parts[0], type_params, keep_type_path=keep_type_path,
                                        keep_qualifier=keep_qualifier))
        else:
            # Single token — it's either just a type or just a name
            types.append(_normalize_type(parts[0], type_params, keep_type_path=keep_type_path,
                                        keep_qualifier=keep_qualifier))

    norm_params = ",".join(types)

    if return_str and not (skip_void_return and return_str.lower() == "void"):
        norm_return = _normalize_type(return_str, type_params, keep_type_path=keep_type_path,
                                        keep_qualifier=keep_qualifier)
        return f"({norm_params}){norm_return}"
    return f"({norm_params})"


#: What stands between a caller-visible parameter name and the parameter's
#: hashed type in a typed stable_id's signature slot.
LABEL_SEPARATOR = ":"


def labelled_parameter(label: Optional[str], hashed_type: str) -> str:
    """One parameter's text in a hashed signature, with the name a CALLER
    writes for it: ``label:Type``, or ``Type`` when callers write none.

    A parameter name is left out of a typed stable_id (renaming it is not a
    change of identity), except the name a call has to spell: a Swift
    argument label (``f(from: 1)`` calls ``func f(from x: Int)``, which is not
    ``func f(to x: Int)``) and a Dart named parameter (``f(a: 1)``). Two
    declarations that differ only there are two callables, and without the
    name they would share an id. ``label`` is that caller-side name as the
    language spells it in a call (a Swift ``_``, a positional parameter:
    ``None``), so a parameter with no label hashes exactly its type. The
    separator cannot occur at the top level of
    a hashed type text (a dictionary's ``[K: V]`` is bracketed), so
    ``a:T`` is not some type's spelling.
    """
    return f"{label}{LABEL_SEPARATOR}{hashed_type}" if label else hashed_type


def normalize_signature_names_first(
    signature: str | None,
    type_params: list[str] | None = None,
    *,
    return_sep: str = ":",
    skip_self: bool = False,
    keep_type_path: bool = False,
    quotes: str = SIGNATURE_QUOTES,
) -> str | None:
    """Normalize a signature where params are ``name: Type`` (Kotlin, Scala, TS, Swift, Rust, Python).

    Input format: ``(name: Type, name: Type): ReturnType`` or
                  ``(name: Type, name: Type) -> ReturnType``
    Output format: ``(Type,Type)ReturnType``

    Args:
        signature: The raw signature string.
        type_params: Declared generic type parameter names.
        return_sep: Separator before return type (``":"`` or ``"->"``)
        skip_self: If True, skip ``self``/``cls`` parameters (Python/Rust).
            Rust's receiver forms are told apart by ``normalize_rust_signature``
            before this skip sees them.
        keep_type_path: Passed to :func:`strip_fqn_prefix` (Kotlin, Scala).
        quotes: The string-literal quotes of :func:`split_params_top_level`
            and :func:`find_matching_paren` (Rust and Scala drop ``'``).
    """
    if not signature:
        return None
    signature = without_comments(signature)  # a comment holds no , or : to split at

    # Split into params part and return type
    paren_close = find_matching_paren(signature, 0, quotes=quotes)
    if paren_close < 0:
        return None

    params_str = signature[1:paren_close]
    rest = signature[paren_close + 1:].strip()

    # Extract return type
    return_str = ""
    if rest.startswith(return_sep):
        return_str = rest[len(return_sep):].strip()
    elif rest.startswith("->"):
        return_str = rest[2:].strip()
    elif rest:
        return_str = rest.strip()

    # Parse params: "name: Type" → extract Type
    raw_params = split_params_top_level(params_str, quotes=quotes)
    types: list[str] = []
    for p in raw_params:
        p = p.strip()
        if not p:
            continue
        # Skip self/cls parameters
        if skip_self and p in ("self", "cls", "&self", "&mut self"):
            continue
        # Find the colon separator — "name: Type"
        colon_idx = p.find(":")
        if colon_idx >= 0:
            type_part = p[colon_idx + 1:].strip()
            types.append(_normalize_type(type_part, type_params, keep_type_path=keep_type_path))
        else:
            # No type annotation (e.g., bare name in Python)
            # Include as-is for untyped params
            types.append(p.strip())

    norm_params = ",".join(types)

    if return_str:
        norm_return = _normalize_type(return_str, type_params, keep_type_path=keep_type_path)
        return f"({norm_params}){norm_return}"
    return f"({norm_params})"


def normalize_signature_php(
    signature: str | None,
    type_params: list[str] | None = None,
) -> str | None:
    """Normalize a PHP signature: ``(Type $name, Type $name): ReturnType``.

    Output format: ``(Type,Type)ReturnType``
    """
    if not signature:
        return None
    signature = without_comments(signature)  # a comment holds no , or : to split at

    paren_close = find_matching_paren(signature, 0)
    if paren_close < 0:
        return None

    params_str = signature[1:paren_close]
    rest = signature[paren_close + 1:].strip()

    return_str = ""
    if rest.startswith(":"):
        return_str = rest[1:].strip()

    raw_params = split_params_top_level(params_str)
    types: list[str] = []
    for p in raw_params:
        p = p.strip()
        if not p:
            continue
        # PHP format: "Type $name" or "Type $name = ..." or "$name" (untyped)
        dollar_idx = p.find("$")
        if dollar_idx > 0:
            type_part = p[:dollar_idx].strip()
            types.append(_normalize_type(type_part, type_params))
        else:
            # Untyped param: "$name" or just name
            types.append(p.strip())

    norm_params = ",".join(types)

    if return_str and return_str.lower() != "void":
        norm_return = _normalize_type(return_str, type_params)
        return f"({norm_params}){norm_return}"
    return f"({norm_params})"


def normalize_signature_go(
    signature: str | None,
    type_params: list[str] | None = None,
) -> str | None:
    """Normalize a Go signature: ``(name Type, name Type) ReturnType``.

    Go has a unique convention where multiple names can share a type:
    ``(a, b int)`` means both are ``int``.  The return type may be
    a tuple: ``(int, error)``.

    Output format: ``(Type,Type)ReturnType``

    Deliberate rewrites (kept exactly; they are what the hash means by "the
    same interface"): a parameter's name is dropped; ONE leading ``*`` is
    stripped from a parameter type and from a single result type (``*T``
    and ``T`` hash alike), and every leading ``*`` from a tuple result
    element; a package qualifier at the head of a type is stripped
    (``*http.Request`` -> ``Request``, ``pkg.List[int]`` -> ``List[int]``)
    by :func:`strip_at_last_dot` (which the Go rules below are written
    against), which leaves a qualifier inside a type
    alone (``[]pkg.T``). No name is hashed: a grouped ``a, b int`` is
    ``int,int`` and a named result list ``(n int, err error)`` is
    ``(int,error)`` (:func:`_go_without_parameter_names`, the rule a function
    type's lists take): Go has no overloading, so a parameter name never has
    to tell two declarations apart, and hashing one would let a rename move
    the id (history: WI-ruduh). A named result list is split by
    :func:`_go_split_top_level`; an unnamed one by
    :func:`_go_split_tuple_result`, because switching it would move ids that
    lose nothing: it does not see braces or strings and reads ``<-`` as a
    bracket, but the elements it makes are written whole, so it loses no
    type.

    Everything else in a type is written. Reducing a parameter's type to its
    last whitespace token would make ``chan int``, ``<-chan int``, ``chan<-
    int`` and ``int`` hash alike, ``func(int) error`` hash as ``error``,
    ``map[string] int`` as ``int``, ``pkg.List[int, string]`` as
    ``string]``, and ``struct{ a int }`` / ``interface{ A() }`` as ``}``; an
    FQN cut at the last dot of a type with no ``[`` would hash ``chan
    pkg.T`` as ``T`` and ``func(x pkg.A) error`` as ``A) error``, in a
    result as well as a parameter. A variadic ``...T`` is ``...`` followed by
    ``T`` normalized as a parameter type. :func:`_go_param_type`,
    :func:`_go_result_type` and :func:`_go_tuple_result_element` each try the
    bare cut first (the leading ``*`` stripped as above, then
    :func:`strip_at_last_dot`; for a parameter, only on a one-token type) and
    keep it when :func:`_go_fqn_cut_is_deliberate` says the only cut was a
    qualifier; otherwise the type is written whole (a parameter or single
    result through :func:`_go_type`). Writing every type whole instead would
    move ids that lose nothing.

    A function type's parameter and result names are left out first, at any
    depth (:func:`drop_go_function_type_parameter_names`):
    ``(cb func(x int) error)`` hashes ``(func(int) error)``.
    """
    if not signature:
        return None
    signature = without_comments(signature)  # a comment holds no , or : to split at

    paren_close = find_matching_paren(signature, 0)
    if paren_close < 0:
        return None

    signature = drop_go_function_type_parameter_names(signature)
    paren_close = find_matching_paren(signature, 0)
    params_str = signature[1:paren_close]
    rest = signature[paren_close + 1:].strip()

    # Return type in Go — could be "(Type, Type)" or "Type"
    return_str = rest.strip()

    types = [
        _go_param_type(p, type_params)
        for p in _go_without_parameter_names(
            [p.strip() for p in _go_split_top_level(params_str) if p.strip()])
    ]
    norm_params = ",".join(types)

    if return_str:
        ret = return_str
        if ret.startswith("(") and ret.endswith(")"):
            # Tuple return: "(int, error)" → normalize each
            norm_ret = "(" + ",".join(
                _go_tuple_result_element(r, type_params)
                for r in _go_result_elements(ret[1:-1])
            ) + ")"
            return f"({norm_params}){norm_ret}"
        return f"({norm_params}){_go_result_type(ret, type_params)}"
    return f"({norm_params})"


#: Keywords that open a Go type: a parameter part starting with one has no name.
#: A pattern, not a set of strings: these are Go source tokens, and two of them
#: spell Symbol kinds, which a string collection in this module would be read as.
_GO_TYPE_KEYWORD_RE = _re.compile(r"chan|func|map|struct|interface")
_GO_IDENT = r"[^\W\d]\w*"
#: A type whose head is a package-qualified name: ``pkg.T``, ``pkg.List[int]``.
_GO_QUALIFIED_HEAD_RE = _re.compile(
    rf"{_GO_IDENT}(?:\.{_GO_IDENT})+(?:\[.*\])?", _re.DOTALL)
#: What a qualifier cut may remove from a parameter or single result type.
_GO_QUALIFIER_CUT_RE = _re.compile(rf"(?:{_GO_IDENT}\.)+")
#: ... and from a tuple result element: a name, pointer stars, a qualifier.
_GO_ELEMENT_CUT_RE = _re.compile(
    rf"(?:(?P<name>{_GO_IDENT})\s+)?\**(?:{_GO_IDENT}\.)+")
#: What a deliberate cut leaves: a bare type name, with type arguments.
_GO_CUT_REST_RE = _re.compile(rf"{_GO_IDENT}(?:\[.*\])?", _re.DOTALL)


#: A ``func`` keyword right before a group: the group is a function type's
#: parameter list (``func(x int) error``), not a declaration's.
_GO_FUNC_KEYWORD_BEFORE_RE = _re.compile(r"\bfunc\s*$")
#: A Go parameter that names itself: a name, then its type (``x int``,
#: ``xs ...int``, ``cb func(int)``).
_GO_NAMED_PARAMETER_RE = _re.compile(rf"(?P<name>{_GO_IDENT})\s+(?=\S)")


def _go_without_parameter_names(parts: list[str]) -> list[str]:
    """A Go parameter or result list's parts with their names left out.

    Go names all of a list's parameters or none: when one part is ``name
    Type``, a part that is a lone identifier is a name that shares the type
    of the next named part (``a, b int`` -> ``int, int``); when none is, a
    lone identifier is a type (``func(int, error)``) and nothing changes."""
    def name_end(part: str) -> int:
        match = _GO_NAMED_PARAMETER_RE.match(part)
        if match is None or _GO_TYPE_KEYWORD_RE.fullmatch(match.group("name")):
            return -1
        return match.end()

    ends = [name_end(p) for p in parts]
    if all(end < 0 for end in ends):
        return parts
    out: list[str] = []
    for index, part in enumerate(parts):
        if ends[index] >= 0:
            out.append(part[ends[index]:])
            continue
        shared = next((j for j in range(index + 1, len(parts)) if ends[j] >= 0), None)
        lone = _re.fullmatch(_GO_IDENT, part) is not None
        out.append(parts[shared][ends[shared]:] if lone and shared is not None else part)
    return out


#: The ``interface`` keyword right before a brace: an interface literal.
_GO_INTERFACE_KEYWORD_BEFORE_RE = _re.compile(r"\binterface\s*$")


def _go_is_function_type_list(text: str, open_at: int, _close: int) -> bool:
    """Whether the group opening at ``text[open_at]`` is a function type's
    parameter list: the ``func`` keyword stands before it, or it stands
    directly inside an interface literal's braces (``interface{ M(x int) }``,
    a method spec; the only other group there is a method's result list,
    which is rewritten alike)."""
    if _GO_FUNC_KEYWORD_BEFORE_RE.search(text, 0, open_at) is not None:
        return True
    brace = innermost_open_bracket(text, open_at)
    return (brace >= 0 and text[brace] == "{"
            and _GO_INTERFACE_KEYWORD_BEFORE_RE.search(text, 0, brace) is not None)


def drop_go_function_type_parameter_names(text: str) -> str:
    """``text`` (a Go type or signature) with the parameter and result names
    of each function type in it left out: ``func(x int) error`` reads
    ``func(int) error``, ``func(a, b int) (n int, err error)`` reads
    ``func(int, int) (int, error)``, at any depth
    (:func:`drop_function_type_parameter_names`). A function type's list is
    a group the ``func`` keyword stands before, or an interface literal's
    method spec (``interface{ M(x int) (n int) }`` reads ``interface{
    M(int) (int) }``), and its result list the group right after
    it; a declaration's own lists are not (its result names stay as
    :func:`normalize_signature_go` writes them)."""
    return drop_function_type_parameter_names(
        text,
        _go_is_function_type_list,
        _go_without_parameter_names,
        results_follow=True,
        split=_go_split_top_level,
    )


def _go_fqn_cut_is_deliberate(text: str, *, element: bool = False) -> bool:
    """Whether :func:`strip_at_last_dot` on ``text`` loses only what Go means to lose.

    True when it changes nothing, or when it removes a package qualifier
    (for a tuple result ``element``, also a name and pointer stars) and
    leaves a bare type name. False when the cut is through a type:
    ``chan pkg.T`` -> ``T``, ``func(pkg.T)`` -> ``T)``.
    """
    out = strip_at_last_dot(text)
    if out == text:
        return True
    cut = text[: len(text) - len(out)]
    pattern = _GO_ELEMENT_CUT_RE if element else _GO_QUALIFIER_CUT_RE
    match = pattern.fullmatch(cut)
    if match is None or not _GO_CUT_REST_RE.fullmatch(out):
        return False
    return _GO_TYPE_KEYWORD_RE.fullmatch(match.groupdict().get("name") or "") is None


def _go_cut_type(text: str, type_params: list[str] | None) -> str:
    """A type whose cut :func:`_go_fqn_cut_is_deliberate` accepted, cut so."""
    t = strip_at_last_dot(text.strip())
    return normalize_generic_params(t, type_params) if type_params else t


def _go_strip_one_star(text: str) -> str:
    return text[1:] if text.startswith("*") else text


def _go_type(text: str, type_params: list[str] | None) -> str:
    """A Go type written whole, with the deliberate rewrites of a parameter.

    Each run of whitespace becomes one space, one leading ``*`` is stripped,
    a package-qualified head is stripped to its name, and a variadic
    ``...T`` is ``...`` followed by ``T`` written the same way.
    """
    t = " ".join(text.split())
    if t.startswith("..."):
        return "..." + _go_type(t[3:], type_params)
    t = _go_strip_one_star(t)
    if _GO_QUALIFIED_HEAD_RE.fullmatch(t):
        t = strip_at_last_dot(t)
    return normalize_generic_params(t, type_params) if type_params else t


def _go_param_type(part: str, type_params: list[str] | None) -> str:
    """The hashed type of one parameter part, its name already left out
    (:func:`_go_without_parameter_names`)."""
    typ = part.strip()
    # The bare cut, tried on a one-token type: one "*" off, qualifier cut.
    old = _go_strip_one_star(typ.split()[-1])
    if len(typ.split()) == 1 and _go_fqn_cut_is_deliberate(old):
        return _go_cut_type(old, type_params)
    return _go_type(typ, type_params)


def _go_result_type(ret: str, type_params: list[str] | None) -> str:
    """The hashed text of a single (unparenthesized) result type."""
    old = _go_strip_one_star(ret)
    if _go_fqn_cut_is_deliberate(old):
        return _go_cut_type(old, type_params)
    return _go_type(ret, type_params)


def _go_tuple_result_element(element: str, type_params: list[str] | None) -> str:
    """The hashed text of one element of a parenthesized result list."""
    old = element.strip().lstrip("*")
    if _go_fqn_cut_is_deliberate(old, element=True):
        return _go_cut_type(old, type_params)
    t = " ".join(old.split())
    return normalize_generic_params(t, type_params) if type_params else t


def _go_result_elements(results: str) -> list[str]:
    """The elements of a parenthesized Go result list, as hashed: a named
    list (``n int, err error``) split by :func:`_go_split_top_level` with its
    names left out (``int``, ``error``; :func:`_go_without_parameter_names`),
    an unnamed one split by :func:`_go_split_tuple_result`
    (:func:`normalize_signature_go` says why)."""
    parts = [p.strip() for p in _go_split_top_level(results) if p.strip()]
    unnamed = _go_without_parameter_names(parts)
    if unnamed == parts:
        return _go_split_tuple_result(results)
    return unnamed


def _go_split_tuple_result(params_str: str) -> list[str]:
    """Split a Go tuple result ``(a, b)`` at its commas, the naive way:
    each of ``<``, ``[`` and ``(`` opens a level and each of ``>``, ``]`` and
    ``)`` closes one, braces and strings are text. Go keeps it for its tuple
    results only: each element it makes is written whole, so it loses no
    type, and splitting there with :func:`split_params_top_level` would move
    ids that lose nothing (``(<-chan int, error)`` would lose a space).
    """
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in params_str:
        if ch in ("<", "[", "("):
            depth += 1
            current.append(ch)
        elif ch in (">", "]", ")"):
            depth = max(0, depth - 1)
            current.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return parts


def _go_split_top_level(params: str) -> list[str]:
    """Split a Go parameter list at its top-level commas.

    Like :func:`split_params_top_level`, and also not inside ``{...}`` (a
    ``struct{ a, b int }`` parameter type) or a string literal (a struct
    tag); ``<`` is not a bracket (in Go it is only the channel arrow, which
    ``split_params_top_level`` takes for one, so ``(c <-chan int, d int)``
    would be one part). Parts are not stripped and empty parts are kept.
    """
    parts: list[str] = []
    depth = 0
    quote = ""
    start = 0
    for i, ch in enumerate(params):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"`":
            quote = ch
        elif ch in "[({":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append(params[start:i])
            start = i + 1
    parts.append(params[start:])
    return parts


def find_matching_paren(s: str, start: int, *, quotes: str = SIGNATURE_QUOTES) -> int:
    """Index of the ``)`` closing the ``(`` at ``start``, or -1 when there is
    none or ``s[start]`` is not ``(``.

    A parenthesis inside a string literal (opened by a character of ``quotes``,
    as in :func:`split_params_top_level`) is text: ``(@A(")") String x)``
    closes at its last ``)``; a scan blind to strings would close it inside
    the string and read the rest as the return type.
    """
    if start >= len(s) or s[start] != "(":
        return -1
    depth = 0
    i = start
    while i < len(s):
        ch = s[i]
        if ch in quotes:
            i = _string_end(s, i, quotes)
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def innermost_open_bracket(text: str, at: int, *, quotes: str = SIGNATURE_QUOTES) -> int:
    """The index of the innermost ``(``, ``[`` or ``{`` of ``text`` still open
    at index ``at``, or -1 when none is. A string literal (opened by a
    character of ``quotes``) is text; ``<`` is no bracket here (a comparison
    or Go's channel arrow would read as one). The function-type rules ask it
    whether a group stands directly in an object type's or an interface
    literal's braces."""
    stack: list[int] = []
    i = 0
    while i < at:
        ch = text[i]
        if ch in quotes:
            i = _string_end(text, i, quotes) + 1
            continue
        if ch in "([{":
            stack.append(i)
        elif ch in ")]}" and stack:
            stack.pop()
        i += 1
    return stack[-1] if stack else -1


#: How many groups deep :func:`drop_function_type_parameter_names` rewrites;
#: a group nested deeper is kept as written. Each level is two Python frames
#: at most, so the bound keeps the rewrite well inside the default stack
#: limit whatever stack the calling analyzer has already used.
FUNCTION_TYPE_REWRITE_DEPTH = 64


def drop_function_type_parameter_names(
    text: str,
    is_parameter_list: Callable[[str, int, int], bool],
    drop_names: Callable[[list[str]], list[str]],
    *,
    declaration: bool = False,
    results_follow: bool = False,
    split: Callable[[str], list[str]] = split_params_top_level,
    quotes: str = SIGNATURE_QUOTES,
) -> str:
    """``text`` with the parameter names of every function type in it left
    out, at any depth; every other character as written.

    A function type's parameter names are for the reader: a value of the type
    is called positionally, so Kotlin ``(x: Int) -> Unit`` and ``(y: Int) ->
    Unit`` are one type, as are Swift ``(_ x: Int) -> Void``, Go ``func(x
    int)`` and TypeScript ``(x: number) => void`` with another name. A typed
    stable_id hashes types, so it hashes none of them: hashed as written,
    renaming a callback's inner parameter would move every id that mentions
    it.

    Each ``(...)`` group of ``text`` (strings skipped) for which
    ``is_parameter_list(text, open, close)`` holds is a function type's
    parameter list: it is split into parameters (``split``), ``drop_names``
    takes the list and gives each parameter back without its name (the
    language's rule: its spelling of a name, Go's ``a, b int`` sharing one
    type), and each is rewritten again, for the function types inside it.
    Any other group is rewritten inside. A parameter ``drop_names`` gives
    back unchanged is written as it was, with the separators between
    parameters, so a text with no named function-type parameter comes back
    byte for byte and its id does not move.

    ``declaration``: ``text`` is a declaration's signature, whose first
    group is its own parameter list (Swift writes it ``(...) -> R``, which
    reads as a function type), so that group is never a function type's.
    ``results_follow`` (Go): a group right after a function type's parameter
    list is its result list (``func() (n int, err error)``), rewritten the
    same way.

    The rewrite recurses once per group nested in a group, so a group nested
    deeper than ``FUNCTION_TYPE_REWRITE_DEPTH`` is kept as written: a
    signature nesting thousands of function types (generated code) would
    otherwise exhaust Python's stack and lose its file. Every signature
    nested less deeply comes back as before.
    """
    def rewrite(t: str, first_is_declaration: bool, depth: int = 0) -> str:
        if "(" not in t or depth > FUNCTION_TYPE_REWRITE_DEPTH:
            return t
        out: list[str] = []
        i = 0
        result_list_at = -1
        while i < len(t):
            ch = t[i]
            if ch in quotes:
                end = _string_end(t, i, quotes)
                out.append(t[i:end + 1])
                i = end + 1
                continue
            if ch != "(":
                out.append(ch)
                i += 1
                continue
            close = find_matching_paren(t, i, quotes=quotes)
            if close < 0:
                out.append(t[i:])  # an unclosed group: the rest as written
                break
            inner = t[i + 1:close]
            own = first_is_declaration and i == 0
            if not own and (i == result_list_at or is_parameter_list(t, i, close)):
                inner = _rewrite_parameters(inner, depth + 1)
                after = close + 1
                while after < len(t) and t[after].isspace():
                    after += 1
                result_list_at = after if results_follow and i != result_list_at else -1
            else:
                inner = rewrite(inner, False, depth + 1)
            out.append(f"({inner})")
            i = close + 1
        return "".join(out)

    def _rewrite_parameters(inner: str, depth: int) -> str:
        parts = split(inner)
        stripped = [p.strip() for p in parts]
        dropped = drop_names(stripped)
        out: list[str] = []
        pos = 0
        for part, new in zip(stripped, dropped, strict=True):
            start = inner.find(part, pos)
            out += [inner[pos:start], rewrite(new, False, depth)]
            pos = start + len(part)
        out.append(inner[pos:])
        return "".join(out)

    return rewrite(text, declaration and text.startswith("("))


def drop_arrow_function_type_parameter_names(
    text: str,
    arrow: "_re.Pattern[str]",
    without_name: "Callable[[str], str] | _re.Pattern[str]",
    *,
    declaration: bool = False,
    split: Callable[[str], list[str]] = split_params_top_level,
    also: Optional[Callable[[str, int, int], bool]] = None,
) -> str:
    """:func:`drop_function_type_parameter_names` for a language whose
    function type is a parameter list its ``arrow`` follows (Kotlin and Swift
    ``->``, TypeScript ``=>``), each parameter's name dropped on its own:
    ``without_name`` gives a parameter back without it, or is the pattern of
    the name prefix to cut from the parameter's start (``x: ``). ``also``
    names more groups that are such a list (TypeScript: an object type's
    method, call and construct signatures, written without the arrow)."""
    def cut_prefix(part: str) -> str:
        match = prefix.match(part) if prefix is not None else None
        return part[match.end():] if match else part

    prefix = without_name if isinstance(without_name, _re.Pattern) else None
    rule = cut_prefix if isinstance(without_name, _re.Pattern) else without_name
    return drop_function_type_parameter_names(
        text,
        lambda t, open_at, close: arrow.match(t, close + 1) is not None or (
            also is not None and also(t, open_at, close)),
        lambda parts: [rule(p) for p in parts],
        declaration=declaration,
        split=split,
    )


# ---------------------------------------------------------------------------
# Grammar availability checking
# ---------------------------------------------------------------------------


def is_grammar_available(grammar_module: str) -> bool:
    """Check if a tree-sitter grammar is available.

    Args:
        grammar_module: The grammar module name (e.g., "tree_sitter_go")

    Returns:
        True if both tree_sitter and the grammar module are importable.
    """
    if importlib.util.find_spec("tree_sitter") is None:
        return False
    if importlib.util.find_spec(grammar_module) is None:
        return False
    return True


# ---------------------------------------------------------------------------
# Iterative tree traversal (avoids RecursionError on deeply nested code)
# ---------------------------------------------------------------------------


def tree_ancestors(root: "tree_sitter.Node", node: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """The nodes around ``node`` in the tree whose root is ``root``, the
    nearest first: what a climb by ``parent`` finds, by one walk down.

    tree-sitter keeps no parent pointers: ``node.parent`` (and
    ``prev_named_sibling``, which asks for the parent) is itself a walk down
    from the root, so a climb by ``parent`` costs the square of the node's
    depth, and one from every node of a nested run (callbacks in callbacks,
    a minified bundle on one line) the cube of its depth. This walk takes the
    same steps the library takes for one ``parent`` (``child_with_descendant``
    from the root) and keeps every node on the way. ``root`` must be the root
    of ``node``'s tree, not a subtree's."""
    found: list["tree_sitter.Node"] = []
    around: Optional["tree_sitter.Node"] = root
    while around is not None and around != node:
        found.append(around)
        around = around.child_with_descendant(node)
    found.reverse()
    return found


class TreeAncestors:
    """:func:`tree_ancestors` of one tree, kept for the last ``kept`` nodes
    asked: an analyzer asks several things of one node (the function around
    a call, the class around it, the scope that binds its callee), and each
    walk costs the node's depth. Each language makes one per tree, with as
    many answers kept as it asks about distinct nodes in a row."""

    def __init__(self, root: "tree_sitter.Node", kept: int = 1) -> None:
        self._root = root
        self._kept_most = kept
        self._kept: dict["tree_sitter.Node", list["tree_sitter.Node"]] = {}

    def __call__(self, node: "tree_sitter.Node") -> list["tree_sitter.Node"]:
        found = self._kept.get(node)
        if found is None:
            if len(self._kept) >= self._kept_most:
                del self._kept[next(iter(self._kept))]
            found = self._kept[node] = tree_ancestors(self._root, node)
        return found


def ancestor_labels(
    node: "tree_sitter.Node",
    label_of: Callable[["tree_sitter.Node"], Optional[str]],
    around: Optional[Iterable["tree_sitter.Node"]] = None,
) -> list[str]:
    """The labels of ``node``'s enclosing scopes, outermost first.

    Walks up the parents of ``node`` (not ``node`` itself) and keeps
    ``label_of(ancestor)`` wherever it is not ``None``. A producer that hashes
    a scope chain (ADR-0035 §1) passes a ``label_of`` naming the ancestors
    that open a scope in its grammar (a CSS ``@media`` query, a LaTeX
    section's title, a CMake ``function``) and joins the result with the
    symbol's own name. ``around`` is ``node``'s ancestors, the nearest first
    (:func:`tree_ancestors`), when the caller has them: a climb by ``parent``
    costs the square of the depth.
    """
    if around is None:
        around = _climb(node)
    labels = [label for label in map(label_of, around) if label is not None]
    labels.reverse()
    return labels


def _climb(node: "tree_sitter.Node") -> Iterator["tree_sitter.Node"]:
    """``node``'s ancestors by ``parent``, the nearest first."""
    while (parent := node.parent) is not None:
        yield parent
        node = parent


def html_element_tag(node: "tree_sitter.Node") -> Optional[str]:
    """The tag name an HTML-family ``element`` (or ``template_element``) opens,
    or ``None`` for any other node.

    The ``label_of`` an element scope chain passes to :func:`ancestor_labels`
    in the component grammars that share tree-sitter-html's element shape
    (Vue, Svelte, Astro): a slot or directive inside ``<div>`` and the same one
    inside ``<section>`` are two identities (ADR-0035 §1).
    """
    if node.type not in ("element", "template_element"):
        return None
    for child in node.children:
        if child.type in ("start_tag", "self_closing_tag"):
            for part in child.children:
                if part.type == "tag_name":
                    return node_own_text(part)
    return None  # pragma: no cover - an element always opens with a tag


def block_prelude(node: "tree_sitter.Node", block_type: str = "block") -> Optional[str]:
    """What precedes a node's own ``block_type`` child, whitespace collapsed,
    or ``None`` for a node with no such child.

    The ``label_of`` for :func:`ancestor_labels` in grammars that hang every
    scope's body on one ``block`` node (SCSS, Puppet): a rule set is labelled
    by its selector list, an at-rule or a conditional by its prelude
    (``@media print``, ``if $x``, ``@else``). The text is cut where the block
    starts, not at the first ``{``, so an interpolation in the prelude
    (``.btn-#{$name}``) stays whole.
    """
    for child in node.children:
        if child.type == block_type:
            text = node.text or b""
            prefix = text[: child.start_byte - node.start_byte]
            return " ".join(prefix.decode("utf-8", errors="replace").split())
    return None


# ---------------------------------------------------------------------------
# File discovery helpers
# ---------------------------------------------------------------------------


#: Symbol kinds that can own a dataflow. A ``module_attr_ref`` anchored to
#: anything else cannot share a caller with a sink, which is the whole point.
_ATTR_OWNER_KINDS: frozenset[str] = frozenset({"function", "method", "constructor"})


def symbols_by_path_index(
    symbols: "Sequence[Symbol]",
) -> dict[str, list["Symbol"]]:
    """Index symbols by their ``path``, for per-file ``enclosing_symbols``.

    Paired with :func:`symbols_for_path` because the KEY FORMAT IS NOT STABLE
    across the pipeline: at the point js_ts builds this index the symbols
    carry ABSOLUTE paths, while the per-file name computed at the emit site is
    repo-RELATIVE. A lookup under the wrong spelling returns an empty list and
    the anchoring silently does nothing. Both halves live here so neither side
    can drift into assuming a format the other does not produce (INV-fafol).
    """
    out: dict[str, list["Symbol"]] = {}
    for sym in symbols:
        out.setdefault(sym.path, []).append(sym)
    return out


def symbols_for_path(
    index: dict[str, list["Symbol"]], *candidates: str,
) -> list["Symbol"]:
    """The symbols for a file, trying each spelling of its path in turn.

    Returns the first non-empty match. An empty result is a real answer (a
    file with no callables), which is why callers must not treat it as an
    error — but see :func:`symbols_by_path_index` for why it is also the
    shape a key mismatch takes.
    """
    for key in candidates:
        hit = index.get(key)
        if hit:
            return hit
    return []


def _innermost_callable_at(
    line: int, symbols: "Sequence[Symbol] | None",
    owner_kinds: "frozenset[str]" = _ATTR_OWNER_KINDS,
) -> "Symbol | None":
    """The narrowest callable whose span contains *line*, or None.

    A taint source must be anchored to the callable that performs the read,
    or it cannot participate in propagation: propagation pairs a source and a
    sink that share a caller. Tree-sitter analyzers pass the FILE
    pseudo-symbol as ``caller_symbol``, so without this a ``module_attr_ref``
    edge's src would be the file while the sink's src is the function, and
    ``process.env.API_KEY -> fs.writeFileSync`` would never meet, though a
    CALL source such as ``os.hostname()`` (already anchored to its function)
    would (INV-fafol).

    RESOLVED BY LINE SPAN, deliberately, rather than by walking tree-sitter
    ancestors to a function node. Span containment needs no per-language
    knowledge of which node kinds are callables, so this stays one rule in one
    place instead of five copies that drift — and the next analyzer inherits
    it rather than reimplementing it. The narrowest containing span wins, so a
    read inside a nested closure is attributed to the closure rather than to
    its enclosing function.

    Returns None when no callable contains the line, which is correct and
    load-bearing: a genuinely module-level read (top-of-file ``process.env``)
    belongs to the file, and the caller keeps its existing pseudo-symbol for
    exactly that case. This must not invent a callable that is not there.

    ``owner_kinds`` widens the set for a language whose package-level
    ``var`` initializer is itself an anchor (go, INV-nopoh / WI-labik): there
    a read in ``var upper = strings.ToUpper`` belongs to ``upper``, as the
    calls in such an initializer already do.
    """
    if not symbols:
        return None
    best: "Symbol | None" = None
    best_lo = best_hi = 0
    for sym in symbols:
        if sym.kind not in owner_kinds:
            continue
        span = getattr(sym, "span", None)
        lo = getattr(span, "start_line", None)
        hi = getattr(span, "end_line", None)
        if lo is None or hi is None or not (lo <= line <= hi):
            continue
        if best is None or (lo >= best_lo and hi <= best_hi):
            best, best_lo, best_hi = sym, lo, hi
    return best


def _scoped_context_kind(
    node: "tree_sitter.Node",
    node_kinds: tuple[str, ...],
) -> str:
    """The syntactic position a scoped-name node occupies, as a node type.

    Walks past any ancestor that is ITSELF a scoped node, because those are
    the outer levels of the same path rather than its context:
    ``std::net`` inside ``use std::net::UdpSocket;`` has a
    ``scoped_identifier`` parent and a ``use_declaration`` grandparent, and
    only the latter answers "what is this path doing here".

    Returns ``""`` at the root, which no caller's ``skip_context_kinds``
    contains — a path with no context outside itself is not a declaration.
    """
    parent = node.parent
    while parent is not None and parent.type in node_kinds:
        parent = parent.parent
    return parent.type if parent is not None else ""


def _has_ancestor_of_kind(
    node: "tree_sitter.Node",
    kinds: tuple[str, ...],
) -> bool:
    """Whether ANY ancestor of ``node`` is one of ``kinds``.

    ``skip_context_kinds`` (via :func:`_scoped_context_kind`) names the
    PROXIMATE context — the nearest ancestor that is not itself another level
    of the same scoped path. That is the right question for a TYPE position,
    where the annotation node sits directly above the path. It is the wrong
    question for an IMPORT, because a grammar is free to wrap the path in
    intermediate nodes, and tree-sitter-rust does exactly that: the braced,
    wildcard and aliased ``use`` forms sit under ``scoped_use_list`` /
    ``use_wildcard`` / ``use_as_clause``, so the proximate context of
    ``std::io`` in ``use std::io::{self, Write};`` is the WRAPPER rather than
    the ``use_declaration`` a caller would naturally name.

    The proximate test handles only the single spelling ``use a::b::c;``;
    every braced / wildcard / aliased spelling would leak into the
    uncatalogued-module gate as a fake attribute read. Asking about ANCESTRY
    states the invariant directly — *a path anywhere inside an import
    declaration is an import* — and is closed over grammar shapes nobody has
    enumerated, so a new wrapper node kind cannot reopen the leak and the skip
    tuple does not have to grow with every grammar shape (INV-pusin).
    """
    parent = node.parent
    while parent is not None:
        if parent.type in kinds:
            return True
        parent = parent.parent
    return False


def emit_module_attribute_refs(
    root: "tree_sitter.Node",
    source: bytes,
    imports: dict[str, str],
    caller_symbol: Symbol,
    lang: str,
    edges_out: list[Edge],
    *,
    node_kinds: tuple[str, ...],
    object_field_names: tuple[str, ...],
    property_field_names: tuple[str, ...],
    pass_id: str,
    run_id: str,
    call_node_kinds: tuple[str, ...] = ("call_expression", "call",),
    call_function_field_names: tuple[str, ...] = ("function", "callee",),
    scoped_path: bool = False,
    skip_context_kinds: tuple[str, ...] = (),
    skip_ancestor_kinds: tuple[str, ...] = (),
    enclosing_symbols: "Sequence[Symbol] | None" = None,
    carrier_call_kinds: tuple[str, ...] = (),
    carrier_receiver_fields: tuple[str, ...] = (),
    carrier_arguments_field: str = "arguments",
    owner_kinds: "frozenset[str]" = _ATTR_OWNER_KINDS,
    is_local_value: "Callable[[tree_sitter.Node], bool] | None" = None,
    carrier_argument_wrapper_kinds: tuple[str, ...] = (),
    attribute_names: "Container[str] | None" = None,
    call_function_wrapper_kinds: tuple[str, ...] = (),
) -> None:
    """Emit ``module_attr_ref`` edges for attribute reads on imported modules.

    This is the tree-sitter counterpart of the per-language helper that
    ships inside ``py.py`` (see WI-guhok).  It targets bare attribute
    accesses like ``process.env.PATH`` (JS), ``System.out`` (Java), or
    ``os.Stdout`` (Go) — an imported-or-global module name followed by
    one or more attribute accesses whose leftmost access is NOT itself
    the callee of a function call.  Callee attribute accesses such as
    ``os.getenv("X")`` or ``System.out.println("x")`` already produce
    ``calls`` edges and would be double-counted if emitted here.

    The emission pairs with ``attributes:`` entries in
    ``io_primitives/*.yaml`` (WI-guhok for Python; this helper extends
    the same mechanism to all tree-sitter-based analyzers — WI-gapam).
    Without an edge to match, ``io-boundaries`` silently under-reports
    ``env_read`` / ``ipc_send`` / ``ipc_recv`` chains on any attribute
    primitive.

    Args:
        root: The tree-sitter node to walk.  Pass the file root for
            module-level reads, or a function body for per-function
            emission.
        source: Raw source bytes used for ``node_text``.
        imports: Map of local-alias name to the fully-qualified module
            name (e.g. ``{"process": "process"}`` in JS,
            ``{"os": "os"}`` in Go).  Base names that are not in this
            map are skipped.
        caller_symbol: The symbol containing the attribute read (used
            as the edge ``src``).
        lang: Language tag for the synthetic edge destination
            (e.g. ``"javascript"`` / ``"java"`` / ``"go"``) — matches
            the ``language`` field of module-attribute sink IDs.
        edges_out: The edge list to append to — mutated in place.
        node_kinds: Tree-sitter node types that represent
            attribute-access nodes in this language.  Tuple because
            some languages use more than one (e.g. JS ``member_expression``
            handles both ``a.b`` and ``a["b"]`` via an ``index_expression``
            sibling that the caller may also want to include).
        object_field_names: Child-field names to try for the base
            (receiver) of the attribute access, in order.  Some grammars
            expose ``object``, others ``value`` or ``operand``.
        property_field_names: Child-field names to try for the attribute
            name.
        call_node_kinds: Tree-sitter node types that represent function
            calls; the helper excludes attribute-access nodes that are
            the callee of such a call so ``calls`` edges are not
            duplicated.
        call_function_field_names: Child-field names to try for the
            callee of a call node.
        call_function_wrapper_kinds: Node types that stand in callee
            position where the grammar misplaces an operator written before
            the call (:func:`called_expression`); the callee is inside.
        skip_context_kinds: Ancestor node types that mean "this scoped
            name is a DECLARATION or a TYPE, not a value being read" —
            ``use_declaration`` / ``using_declaration`` for imports,
            ``scoped_type_identifier`` / ``generic_type`` /
            ``function_definition`` / ``declaration`` for type
            positions.  Empty by default (javascript, java and go pass
            nothing).

            The walk below treats every scoped node outside callee
            position as an attribute read, and in a ``scoped_path``
            language a ``use`` path and a return-type path are both
            scoped nodes.  The ``use`` case is a DUPLICATE HOME — the
            analyzer already emits that statement as an ``imports``
            edge — so emitting it here would re-enter, as a
            ``module_attr_ref``, the fact ``verify_claims`` deliberately
            excludes as an import (``use std::fs;`` alone would put
            ``std`` and ``std.fs`` on the uncatalogued-module list and
            withhold the boundary verdict) (INV-pusin).  A return type
            has no second home and is simply not a read.

            THE ANCESTOR IS RESOLVED PAST THE NESTED-PREFIX LEVELS, not
            from the immediate parent: ``std::net`` inside
            ``use std::net::UdpSocket;`` has a ``scoped_identifier``
            parent, and only the first ancestor OUTSIDE ``node_kinds``
            says what syntactic position the whole path occupies.

            USE THIS FOR TYPE POSITIONS, NOT FOR IMPORTS.  It matches one
            PROXIMATE context, so it sees only the shapes whose grammar
            puts the path directly under the named node.  Imports want
            ``skip_ancestor_kinds`` below.
        skip_ancestor_kinds: Node types that mean "this scoped name is
            inside an IMPORT declaration", matched against EVERY ancestor
            rather than only the proximate one.  Empty by default.

            ``skip_context_kinds`` alone is not enough for imports:
            tree-sitter-rust wraps the braced, wildcard and aliased
            ``use`` forms in ``scoped_use_list`` / ``use_wildcard`` /
            ``use_as_clause``, so the proximate context of ``std::io`` in
            ``use std::io::{self, Write};`` is the wrapper and the path
            would leak as a read.  Enumerating the wrappers would fix
            those three and leave the next grammar shape to leak; asking
            about ancestry states the invariant directly (*a path
            anywhere inside an import declaration is an import*) and is
            closed over shapes nobody has enumerated (INV-pusin).  See
            :func:`_has_ancestor_of_kind`.
        carrier_call_kinds: INV-hopib. Call node types whose use of an
            attribute is recorded on its edge as ``meta["attr_carrier"]`` =
            ``<callee as spelled>@<call line>``: the attribute is a direct
            child of the call's ``carrier_arguments_field`` node, or its
            receiver -- a ``carrier_receiver_fields`` child of the call
            (java's ``object``), or the object of the member access that is
            the call's callee (``os.Stdout.Write(b)``). A stream-object row
            is matched wherever the object is used, so ``io.WriteString(
            os.Stderr, k)`` makes ``os.Stderr`` a taint sink beside the call
            that writes; the carrier is what lets taint report the write once
            and lets a surviving stream finding name its call. Empty (the
            default) stamps nothing; cpp and rust pass nothing, since their
            stream writes are ``<<`` expressions and ``stdout()`` calls, not
            attribute uses inside a call.
        carrier_receiver_fields: see ``carrier_call_kinds``.
        carrier_arguments_field: the call's arguments field name.
        carrier_argument_wrapper_kinds: node types a grammar puts BETWEEN an
            argument and the arguments node (tree-sitter-kotlin's
            ``value_argument``); a use inside one is still handed to the call.
            Empty by default.
        attribute_names: when given, only an access whose attribute is one of
            these is a read. For a language that calls a parameterless method
            without parentheses (scala's ``System.currentTimeMillis``), an
            access on the module is not necessarily a FIELD read, and the
            caller names the fields (WI-rabum). None, the default, keeps every
            attribute.
        owner_kinds: the symbol kinds a read may be anchored on (see
            :func:`_innermost_callable_at`). Defaults to callables.
        is_local_value: given the base node of an attribute access whose
            text names an import, True when a LOCAL binding of that name is
            in scope there instead -- ``func f(os T) { _ = os.Args }`` reads
            a field of ``os`` the parameter, not the package. Such a read is
            skipped. The scope is the caller's (go's ``_GoLocalScope``);
            None, the default, treats every import-named base as the import.
            Not consulted on ``scoped_path``
            languages, whose ``::`` paths cannot be shadowed by a value.
        scoped_path: When True, switches the helper to a left-recursive
            path-walk model used by languages whose scoped access is
            not a binary ``object`` / ``property`` pair.  Rust's
            ``scoped_identifier`` and C++'s ``qualified_identifier``
            parse ``std::env::consts::OS`` as a nested chain of
            ``path`` + ``name`` children — the helper walks left via
            the path field to find the leftmost identifier, checks it
            against the imports map, and emits edges whose module path
            and qualified name keep the language's own ``::`` separator
            (INV-rilit; ADR-0036 makes the id's path slot
            colon-tolerant).  Catalog matching still works because
            ``IoBoundaryCatalog`` registers both ``::`` and ``.``
            forms in its qualified-name index.

    FIELD NAMES MAY NAME A CHILD BY POSITION OR TYPE. Every ``*_field_names`` /
    ``*_fields`` / ``*_field`` argument goes through :func:`_child_by_fields`,
    where a name beginning ``@`` selects a NAMED child instead of a field:
    ``@first``, ``@last``, or ``@<node type>``. tree-sitter-kotlin declares no
    fields on ``navigation_expression`` or ``call_expression``, so kotlin
    passes ``@first`` / ``@last`` / ``@value_arguments`` (WI-rabum).

    A BACKTICK-QUOTED attribute names the member it quotes: kotlin writes
    ``System.`in``` because ``in`` is a keyword there.
    """
    # tree-sitter's Python bindings return a fresh wrapper object on each
    # accessor call, so `id()` is unstable across two walks of the same
    # tree.  The underlying node carries a stable integer ``.id`` — use
    # that as the key for the callee-detection set.
    callee_attr_ids: set[int] = set()
    for node in iter_tree(root):
        if node.type not in call_node_kinds:
            continue
        callee = called_expression(node, call_function_field_names, call_function_wrapper_kinds)
        if callee is None:
            continue
        if callee.type in node_kinds:
            callee_attr_ids.add(callee.id)

    for node in iter_tree(root):
        if node.type not in node_kinds:
            continue
        if node.id in callee_attr_ids:
            continue
        if skip_context_kinds and _scoped_context_kind(
                node, node_kinds) in skip_context_kinds:
            continue
        if skip_ancestor_kinds and _has_ancestor_of_kind(
                node, skip_ancestor_kinds):
            continue
        base = _child_by_fields(node, object_field_names)
        prop = _child_by_fields(node, property_field_names)
        if base is None or prop is None:
            continue
        base_text = node_text(base, source)
        attr_name = node_text(prop, source)
        if len(attr_name) > 2 and attr_name[0] == attr_name[-1] == "`":
            attr_name = attr_name[1:-1]
        if attribute_names is not None and attr_name not in attribute_names:
            continue
        if scoped_path:
            # Left-recursive walk: the base may itself be a scoped_identifier
            # (``std::env`` inside ``std::env::consts``).  Walk left via the
            # first object_field_name until we bottom out at a terminal
            # identifier — that's the alias we check against imports.
            leftmost = base
            while leftmost.type in node_kinds:
                inner = _child_by_fields(leftmost, object_field_names)
                if inner is None:  # pragma: no cover
                    # Grammar variation guard: a node whose type is in
                    # node_kinds but whose ``object_field_names`` resolve
                    # to nothing is malformed — the outer node check would
                    # have failed too.  Break to avoid an infinite loop.
                    break
                leftmost = inner
            leftmost_text = node_text(leftmost, source)
            if leftmost_text not in imports:
                continue
            # Replace the leftmost alias with its real module, KEEPING the
            # language's own separator (INV-rilit).
            #
            # ``::`` is NOT dot-normalised to ``.``. ADR-0036 (D1a) makes the
            # path slot the one colon-TOLERANT slot in the grammar, and
            # ``symbol_path_slot`` carries
            # ``rust:std::fs:0-0:write:external_symbol`` as a worked example;
            # ``symbol_name_slot`` is span-anchored for the same reason.
            # ``imports`` and ``calls`` edges spell the module ``std::io``, so
            # a dotted ``std.io`` here would split one module into TWO NODES
            # and answer every per-dependency question over half a population.
            real_leftmost = imports[leftmost_text]
            real_module = real_leftmost + base_text[len(leftmost_text):]
        else:
            if base_text not in imports:
                continue
            if is_local_value is not None and is_local_value(base):
                continue
            real_module = imports[base_text]
        # The qualified name joins with the SAME separator the module uses, so
        # one id never mixes conventions (``std.numbers::pi``).
        sep = "::" if scoped_path else "."
        qname = f"{real_module}{sep}{attr_name}"
        line_no = node.start_point[0] + 1
        owner = _innermost_callable_at(line_no, enclosing_symbols, owner_kinds)
        carrier = _attr_carrier(
            node, source, node_kinds, object_field_names,
            call_function_field_names, carrier_call_kinds,
            carrier_receiver_fields, carrier_arguments_field,
            carrier_argument_wrapper_kinds, call_function_wrapper_kinds,
        )
        # Through the factory (ADR-0036 Ruling 1). A scoped path names its
        # last component alone: ``std::env::consts::OS`` in the name slot
        # would hold ``::`` and not parse, while the path slot already carries
        # ``std::env::consts`` -- and the last component is exactly the name
        # finalize gives the boundary node when it parses the qualified
        # spelling from the right (``std::numbers::pi`` under module ``std``
        # -> ``pi``), so the boundary node's name is the same either way
        # (history: WI-tatop R1; rust and cpp are the scoped_path languages).
        edges_out.append(Edge.create(
            src=(owner.id if owner is not None else caller_symbol.id),
            dst=make_symbol_id(
                lang, real_module, 0, 0,
                qname.rsplit(sep, 1)[-1] if scoped_path else qname, "attribute",
            ),
            edge_type="module_attr_ref",
            line=line_no,
            origin=pass_id,
            origin_run_id=run_id,
            evidence_type="module_attribute_reference",
            meta={"attr_carrier": carrier} if carrier is not None else None,
        ))


def _child_by_fields(
    node: "tree_sitter.Node", names: tuple[str, ...],
) -> "tree_sitter.Node | None":
    """The first child one of ``names`` selects, trying them in order.

    A plain name is a tree-sitter FIELD. A name beginning ``@`` selects a NAMED
    child instead -- ``@first``, ``@last``, or ``@<node type>`` (the first named
    child of that type) -- for a grammar that declares no fields on the node
    (tree-sitter-kotlin's ``navigation_expression`` and ``call_expression``,
    WI-rabum). One resolver for every field argument of
    :func:`emit_module_attribute_refs`, so the attribute walk and the carrier
    walk cannot read a node's parts two different ways.
    """
    for name in names:
        if not name.startswith("@"):
            child = node.child_by_field_name(name)
        elif name == "@first":
            child = node.named_children[0] if node.named_child_count else None
        elif name == "@last":
            child = node.named_children[-1] if node.named_child_count else None
        else:
            child = next(
                (c for c in node.named_children if c.type == name[1:]), None)
        if child is not None:
            return child
    return None


def called_expression(
    call: "tree_sitter.Node", function_fields: tuple[str, ...],
    wrapper_kinds: tuple[str, ...],
) -> "tree_sitter.Node | None":
    """What a call node calls, past an operator the grammar misplaced.

    tree-sitter-typescript reads ``await api.get<T>(u)`` as a call of ``await
    api.get``: with type arguments, an operator written before the call binds
    to the callee and not to the call. JavaScript itself has no such reading (a
    callee that awaits is written in parentheses), so an operator node in
    callee position always means this, and the callee is its last operand."""
    callee = _child_by_fields(call, function_fields)
    while callee is not None and callee.type in wrapper_kinds:
        callee = callee.named_children[-1]
    return callee


def _attr_carrier(
    node: "tree_sitter.Node",
    source: bytes,
    node_kinds: tuple[str, ...],
    object_field_names: tuple[str, ...],
    call_function_field_names: tuple[str, ...],
    call_kinds: tuple[str, ...],
    receiver_fields: tuple[str, ...],
    arguments_field: str,
    argument_wrapper_kinds: tuple[str, ...] = (),
    function_wrapper_kinds: tuple[str, ...] = (),
) -> Optional[str]:
    """``<callee>@<line>`` of the call that USES ``node``, or None (INV-hopib).

    See ``carrier_call_kinds`` on :func:`emit_module_attribute_refs`. Node
    identity is compared by ``.id``: tree-sitter returns a fresh wrapper per
    accessor call. An argument wrapper (``argument_wrapper_kinds``) is stepped
    over before asking whether the use is an argument; the receiver and callee
    tests are about the node itself and never step.
    """
    parent = node.parent
    if not call_kinds or parent is None:
        return None
    holder = parent
    while holder.type in argument_wrapper_kinds and holder.parent is not None:
        holder = holder.parent
    grand = parent.parent
    while grand is not None and grand.type in function_wrapper_kinds:
        grand = grand.parent
    call = begin = None
    holder_parent = holder.parent
    if holder_parent is not None and holder_parent.type in call_kinds:
        args = _child_by_fields(holder_parent, (arguments_field,))
        if args is not None and args.id == holder.id:
            call = holder_parent
    if call is None and parent.type in call_kinds:
        if any(
            (r := _child_by_fields(parent, (f,))) is not None and r.id == node.id
            for f in receiver_fields
        ):
            call = parent
    if (
        call is None
        and parent.type in node_kinds
        and grand is not None
        and grand.type in call_kinds
        and (o := _child_by_fields(parent, object_field_names)) is not None
        and o.id == node.id
        and (c := called_expression(
            grand, call_function_field_names, function_wrapper_kinds)) is not None
        and c.id == parent.id
    ):
        call, begin = grand, parent
    if call is None:
        return None
    args = _child_by_fields(call, (arguments_field,))
    end = args.start_byte if args is not None else call.end_byte
    callee = source[(begin or call).start_byte:end].decode("utf-8", "replace").strip()
    return f"{callee}@{call.start_point[0] + 1}"


def make_file_finder(patterns: list[str]) -> Callable[[Path], Iterator[Path]]:  # pragma: no cover
    """Create a file finder function for specific patterns.

    Args:
        patterns: Glob patterns to match (e.g., ["*.go"], ["*.rs"])

    Returns:
        A function that yields matching files from a repo root.
    """

    def finder(repo_root: Path) -> Iterator[Path]:
        yield from find_files(repo_root, patterns)

    return finder


# ---------------------------------------------------------------------------
# TreeSitterAnalyzer base class
# ---------------------------------------------------------------------------


class TreeSitterAnalyzer:
    """Base class for tree-sitter-based language analyzers.

    Encapsulates the two-pass architecture every tree-sitter analyzer uses:
      Pass 1: Discover files, parse with tree-sitter, extract symbols
      Pass 2: Re-walk ASTs, resolve calls/imports against global symbol registry

    Subclasses configure via class attributes and override template methods
    for language-specific extraction logic.

    How It Works
    ------------
    1. Check grammar availability (``_check_grammar_available``)
    2. Initialize parser and AnalysisRun
    3. Pass 1: ``extract_symbols_from_file()`` for each source file
    4. Build global symbol registry via ``register_symbol()``
    5. Pass 2: ``extract_edges_from_file()`` for each file
    6. Pass 2b: ``extract_usage_contexts_from_file()`` for each file
    7. ``post_process()`` hook for cross-cutting concerns
    8. Assemble and return AnalysisResult

    Why This Design
    ---------------
    The base class captures the two-pass scaffolding so subclasses focus solely on
    language-specific extraction logic. Analyzers can override any template
    method, or override ``analyze()`` entirely for full control.

    Grammar Modes
    -------------
    Two ways to specify the grammar:

    - ``grammar_module = "tree_sitter_go"`` — direct package import
    - ``language_pack_name = "nim"`` — uses tree_sitter_language_pack

    Exactly one should be set. The base class handles availability checking
    and parser creation for both modes.

    Example (simple analyzer)::

        class NimAnalyzer(TreeSitterAnalyzer):
            lang = "nim"
            file_patterns = ["*.nim", "*.nims"]
            language_pack_name = "nim"

            def extract_symbols_from_file(self, tree, source, file_path,
                                          rel_path, run):
                analysis = FileAnalysis()
                for node in iter_tree(tree.root_node):
                    if node.type == "proc_declaration":
                        # ... extract symbol
                return analysis

            def extract_edges_from_file(self, ...):
                # ... extract edges
                return edges

        _analyzer = NimAnalyzer()

        @register_analyzer("nim")
        def analyze_nim(repo_root, max_files=None):
            return _analyzer.analyze(repo_root, max_files)
    """

    # -- Required configuration (set by subclass) --------------------------
    lang: str = ""
    """Language identifier (e.g., "go", "rust", "python")."""

    pass_id: str = ""
    """Pass identifier (e.g., "go", "rust" — no legacy "-v1" suffix per INV-morag PR 2)."""

    pass_version: str = ""
    """Code-hash of the analyzer module (via compute_pass_version)."""

    file_patterns: ClassVar[list[str]] = []
    """Glob patterns for source files (e.g., ["*.go"], ["*.rs"])."""

    # -- Grammar source: exactly one of these should be set ----------------
    #
    # Read-only PROPERTIES rather than `Optional[str] = None` class attributes.
    # Subclasses declare them the usual way — `grammar_module =
    # "tree_sitter_go"` in the class body: a subclass class-attribute precedes
    # this base in the MRO, so `self.grammar_module` returns the string, while a
    # subclass that declares neither falls through to the property and gets
    # `None`.
    #
    # Why: analyzer subclasses narrow one of these from `str | None` to `str`,
    # which mypy reports as `mutable-override` — a covariant override of a
    # MUTABLE attribute — at every subclass. An attribute that is only ever
    # *read* has no business being declared mutable, so the fix belongs in the
    # declaration, not in each subclass.
    #
    # `ClassVar[str] = ""`, matching the `lang` / `pass_id` sentinels a few lines
    # up, would be a LIVE BEHAVIOUR CHANGE: the `is not None` checks below
    # (`_check_grammar_available`, `_create_parser`) would become permanently
    # true, so every language-pack analyzer would call
    # `importlib.import_module("")`; and `_get_config_dict` feeds
    # `compute_config_fingerprint`, a PERSISTED cache key, so every analyzer's
    # `config_fingerprint` would change. `ClassVar` alone does not silence the
    # error, and `Final` makes it worse (it adds "cannot assign to final name"
    # at every subclass).
    #
    # Sharp edge: a CLASS-level read (`TreeSitterAnalyzer.grammar_module`)
    # yields the property object rather than `None` (`grammar_distribution`
    # accounts for this), and `self.grammar_module = ...` raises.
    @property
    def grammar_module(self) -> Optional[str]:
        """Direct grammar package name (e.g., "tree_sitter_go")."""
        return None

    @property
    def language_pack_name(self) -> Optional[str]:
        """Language-pack grammar name (e.g., "nim")."""
        return None

    @classmethod
    def grammar_distribution(cls) -> Optional[str]:
        """The PyPI distribution that supplies this analyzer's grammar (WI-pakof).

        ``tree-sitter-<lang>`` for a dedicated wheel (the module's
        underscores are the distribution's hyphens: ``tree_sitter_c_sharp``
        is ``tree-sitter-c-sharp``), ``tree-sitter-language-pack`` for a
        pack grammar, ``None`` when the class declares neither. Read at
        CLASS level, where an undeclared slot is the base property object.
        """
        module = getattr(cls, "grammar_module", None)
        if isinstance(module, str):
            return module.replace("_", "-")
        if isinstance(getattr(cls, "language_pack_name", None), str):
            return "tree-sitter-language-pack"
        return None

    # -- Optional configuration --------------------------------------------
    resolver_class: type = NameResolver
    """Resolver class for symbol lookup during Pass 2."""

    create_file_symbols: bool = False
    """Whether to emit file-level symbols for each source file."""

    supports_max_files: bool = False
    """Whether analyze() should respect the max_files parameter."""

    self_keywords: ClassVar[frozenset[str]] = frozenset({"self"})
    """Tokens that refer to the current instance in this language.

    Python/Ruby/Rust/Swift use ``self``, Java/C#/Kotlin use ``this``.
    Subclasses override for their language.  Used by
    ``resolve_receiver_type()`` to anchor field-chain resolution.
    """

    # -- Template methods: grammar setup -----------------------------------

    def _get_config_dict(self) -> dict[str, Any]:
        """Return the analyzer's effective configuration dict for
        ``config_fingerprint`` derivation.

        The fingerprint is derived from this class's identity + grammar +
        file-pattern set, so distinct passes do not collapse onto the
        default ``AnalysisRun.config_fingerprint`` (sha256 of ``{}``)
        (INV-lidul). Subclasses override this one method to thread real
        per-run config (e.g., file globs, language filters).
        """
        return {
            "class": f"{type(self).__module__}.{type(self).__name__}",
            "lang": self.lang,
            "pass_id": self.pass_id or self.lang,
            "file_patterns": list(self.file_patterns),
            "grammar_module": self.grammar_module,
            "language_pack_name": self.language_pack_name,
            "create_file_symbols": self.create_file_symbols,
        }

    def _stamp_config_fingerprint(self, run: AnalysisRun) -> None:
        """Replace the default config_fingerprint with one derived from
        ``self._get_config_dict()``.

        Derives a stable fingerprint from the analyzer's effective config,
        in place of the ``sha256``-of-``{}`` default, so distinct analyzers register
        distinct fingerprints and within-analyzer config changes
        propagate via ``compute_pass_version``. Delegates to the shared
        :func:`ir.compute_config_fingerprint` primitive (also used by the
        orchestrator chokepoint, the linker registry, and the synthesis
        passes) so every producer hashes identity the same way.
        """
        run.config_fingerprint = compute_config_fingerprint(self._get_config_dict())

    def _extend_toolchain(self, run: AnalysisRun) -> None:
        """Extend ``run.toolchain`` with grammar/library version info.

        ``AnalysisRun.create`` defaults ``toolchain`` to ``{"name": "python", "version": <host>}`` via
        ``_get_python_toolchain``. That default is correct for the host
        but doesn't capture the actual dependency chain that produced
        this analysis — every TreeSitter analyzer depends on the
        ``tree_sitter`` library + a grammar (either ``self.grammar_module``
        like ``tree_sitter_go`` or a language-pack name like
        ``self.language_pack_name``). This method appends those into
        ``run.toolchain`` so cache fingerprinting and reproducibility
        comparisons can tell apart two runs that used different grammar
        versions on the same host Python (INV-nihug).

        The keys appended:
        - ``tree_sitter_version``: package version of the ``tree_sitter`` lib.
        - ``grammar_module``: name of the grammar source module (e.g.,
          ``tree_sitter_go``), or ``language_pack:<lang>`` for pack-backed
          grammars.
        - ``grammar_version``: when the grammar package exposes
          ``__version__``, capture it.
        """
        # tree_sitter library version (via importlib.metadata since
        # tree_sitter doesn't expose ``__version__`` at the module level).
        try:
            from importlib.metadata import PackageNotFoundError, version as _pkg_version
            try:
                run.toolchain["tree_sitter_version"] = _pkg_version("tree_sitter")
            except PackageNotFoundError:  # pragma: no cover - defensive
                pass
        except ImportError:  # pragma: no cover - defensive
            pass
        # Grammar source identifier (grammar module name or language-pack key)
        if self.grammar_module is not None:
            run.toolchain["grammar_module"] = self.grammar_module
            try:
                from importlib.metadata import (
                    PackageNotFoundError as _PnfE,
                    version as _pv,
                )
                try:
                    run.toolchain["grammar_version"] = _pv(self.grammar_module)
                except _PnfE:  # pragma: no cover - some grammars unpackaged
                    pass
            except ImportError:  # pragma: no cover - defensive
                pass
        elif self.language_pack_name is not None:
            run.toolchain["grammar_module"] = (
                f"language_pack:{self.language_pack_name}"
            )

    def _check_grammar_available(self) -> bool:
        """Check if the tree-sitter grammar is available.

        Default implementation handles both grammar_module and
        language_pack_name modes. Override for custom availability logic.

        Returns:
            True if grammar is importable and usable.
        """
        if self.grammar_module is not None:
            return is_grammar_available(self.grammar_module)
        if self.language_pack_name is not None:
            if importlib.util.find_spec("tree_sitter") is None:
                return False  # pragma: no cover
            if importlib.util.find_spec("tree_sitter_language_pack") is None:
                return False  # pragma: no cover
            try:
                from tree_sitter_language_pack import get_language

                get_language(self.language_pack_name)
                return True
            except Exception:  # pragma: no cover
                return False
        return False  # pragma: no cover - no grammar configured

    def _create_parser(self) -> "tree_sitter.Parser":
        """Create and return a tree-sitter parser.

        Default implementation handles both grammar_module and
        language_pack_name modes. Override for custom parser setup.

        Returns:
            A configured tree-sitter Parser instance.
        """
        import tree_sitter

        if self.grammar_module is not None:
            mod = importlib.import_module(self.grammar_module)
            lang = tree_sitter.Language(mod.language())
            return tree_sitter.Parser(lang)

        # language_pack_name mode
        from tree_sitter_language_pack import get_language

        lang = get_language(self.language_pack_name)
        return tree_sitter.Parser(lang)

    # -- Template methods: symbol extraction (Pass 1) ----------------------

    def parse_source(
        self, parser: "tree_sitter.Parser", source: bytes,
    ) -> "tuple[bytes, tree_sitter.Tree]":
        """Parse one file's bytes, with the option to rewrite them first.

        Template method. The default is one parse of the bytes as read, which is
        what every analyzer wants; an analyzer whose grammar LAGS the language it
        parses may override this to rewrite spellings the grammar cannot handle
        (INV-bisok: tree-sitter-swift 0.7.3 against Swift 6.1). Two rules bind
        such an override, and the base class states them here because they are
        what make the hook safe rather than a licence to edit source:

        1. **The rewrite must preserve byte length**, so every span the analyzer
           reports still points at the real file. Substituting one character for
           another is fine; deleting or inserting is not.
        2. **The hook must be idempotent on its own output.** Pass 1 stores the
           returned bytes and Pass 2 re-parses THEM through this hook, so
           ``parse_source(parser, returned_bytes)`` must give the returned tree
           again. The tree may be the parse of a respelling of the returned
           bytes that the analyzer never reads text from (Swift parses ``_$foo``
           spelled ``__foo`` and reads the name from the real bytes; WI-jujog).

        Returns:
            The bytes to record for this file, and their parse tree.
        """
        return source, parser.parse(source)

    def extract_symbols_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        run: AnalysisRun,
    ) -> FileAnalysis:
        """Extract symbols from a single parsed file.

        Override this method with language-specific symbol extraction.
        Default returns empty FileAnalysis.

        Args:
            tree: Parsed tree-sitter tree
            source: Raw source bytes
            file_path: Absolute path to the file
            rel_path: Path relative to repo root
            run: Current AnalysisRun for provenance

        Returns:
            FileAnalysis with symbols and symbol_by_name populated.
        """
        return FileAnalysis()  # pragma: no cover

    def get_import_aliases(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
    ) -> dict[str, str]:
        """Extract import alias to module path mappings.

        Used during Pass 2 for call disambiguation (e.g., "np" -> "numpy").
        Default returns empty dict.

        Args:
            tree: Parsed tree-sitter tree
            source: Raw source bytes

        Returns:
            Mapping of alias name to full module path.
        """
        return {}

    # -- Template methods: edge extraction (Pass 2) ------------------------

    #: The complete symbol list of the file Pass 2 is on; set by ``analyze()``
    #: around each ``extract_edges_from_file`` call. See ``file_symbols``.
    _current_file_symbols: Optional[list[Symbol]] = None

    def file_symbols(self, local_symbols: dict[str, Symbol]) -> list[Symbol]:
        """Every symbol of the file Pass 2 is on, not the name-keyed view.

        ``extract_edges_from_file`` receives ``symbol_by_name``, which keeps
        ONE symbol per name. Where a language lets two declarations in one
        file share a name -- an Erlang ``-ifdef``/``-else`` pair, a C
        ``#ifdef`` alternative, an overload -- all but the last are gone
        before any edge is extracted, and a lookup for the enclosing symbol
        of a call inside a lost one returns a symbol that does not contain
        it (INV-mozas). An analyzer that needs the declarations themselves
        reads this list instead.

        Outside ``analyze()`` (a test calling Pass 2 directly) there is no
        list to hand over, so this returns the dict's distinct values.
        """
        if self._current_file_symbols is not None:
            return self._current_file_symbols
        return list({s.id: s for s in local_symbols.values()}.values())

    def extract_edges_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        local_symbols: dict[str, Symbol],
        global_symbols: dict[str, Symbol],
        run: AnalysisRun,
        import_aliases: dict[str, str],
        resolver: NameResolver,
    ) -> list[Edge]:
        """Extract edges from a single parsed file.

        Override for language-specific edge extraction.
        Default returns empty list.

        Args:
            tree: Parsed tree-sitter tree
            source: Raw source bytes
            file_path: Absolute path to the file
            rel_path: Path relative to repo root
            local_symbols: Symbol-by-name dict for this file
            global_symbols: All symbols across all files
            run: Current AnalysisRun for provenance
            import_aliases: Import alias mappings from get_import_aliases
            resolver: Configured name resolver for symbol lookup

        Returns:
            List of Edge instances.
        """
        return []  # pragma: no cover

    def extract_usage_contexts_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        symbol_by_name: dict[str, Symbol],
    ) -> list[UsageContext]:
        """Extract UsageContext records for framework pattern matching.

        Default returns empty list. Override for route-emitting analyzers.

        Args:
            tree: Parsed tree-sitter tree
            source: Raw source bytes
            file_path: Absolute path to the file
            symbol_by_name: Symbol-by-name dict for this file

        Returns:
            List of UsageContext instances.
        """
        return []

    # -- Template methods: Pass-1 state (parallel-ready Pass 1) -------------

    #: True for an analyzer whose Pass 1 of a file only ADDS to the state it
    #: keeps for the run, never reads what other files added, and that
    #: declares that state with :meth:`fresh_pass1_state` and
    #: :meth:`merge_pass1_state`. The base loop may then read runs of files
    #: in forked workers. False (the default): Pass 1 runs in this process.
    declares_pass1_state: ClassVar[bool] = False

    #: True for an analyzer that keeps nothing of its own between files:
    #: Pass 1 of a file reads and writes only what it returns, and Pass 2 of
    #: a file reads only what the base loop hands it and changes nothing but
    #: its own edges and usage contexts. Both passes may then run in forked
    #: workers with no state to declare: Pass-1 state is ``None``, the
    #: Pass-1 facts are empty, and no file leaves effects. A survey of the
    #: code cannot show that an analyzer qualifies (a helper can keep
    #: module state, Pass 2 can change a Pass-1 ``Symbol``), so an analyzer
    #: says so only once ``parallel_parity`` finds its forked output equal
    #: to its serial output.
    keeps_no_pass_state: ClassVar[bool] = False

    #: True for an analyzer that runs its own two-pass loop (it overrides
    #: ``analyze``) and shares that loop's files among forked workers with
    #: :func:`files_in_workers`. It declares nothing to the base loop; the
    #: flag says that its forked output must equal its serial output, which
    #: ``parallel_parity`` checks.
    own_loop_in_workers: ClassVar[bool] = False

    #: The names of the containers on ``self`` (dicts, lists, sets) that
    #: Pass 2 of a file only adds to and never reads, typically each file's
    #: import table: for each file they start empty, and what the file adds
    #: is its effect, added to the run's containers in file order. With
    #: nothing else kept between files in Pass 2, naming them is all the
    #: declaring an analyzer needs (:meth:`pass2_facts` is then empty).
    pass2_file_tables: ClassVar[tuple[str, ...]] = ()

    #: True for an analyzer whose Pass 2 keeps the promises of
    #: :meth:`pass2_facts`: it reads cross-file facts only from the bundle
    #: that method returns (or from ``self``, as Pass 1 left it), and what
    #: else a file's Pass 2 leaves behind comes back as its effects. Pass 2
    #: may then run in forked workers.
    declares_pass2_facts: ClassVar[bool] = False

    @classmethod
    def forks_pass1(cls) -> bool:
        """Whether Pass 1 of a run over a list of files may be shared among
        forked workers. The one place the question is answered: the base
        loop and ``parallel_parity`` both read it."""
        return cls.declares_pass1_state or cls.keeps_no_pass_state

    @classmethod
    def forks_pass2(cls) -> bool:
        """Whether Pass 2 may be shared among forked workers: the analyzer
        declares what its Pass 2 reads and leaves (:attr:`declares_pass2_facts`,
        :attr:`pass2_file_tables`) or keeps nothing between files. The one
        place the question is answered: the base loop and
        ``parallel_parity`` both read it."""
        return (cls.declares_pass2_facts or bool(cls.pass2_file_tables)
                or cls.keeps_no_pass_state)

    def fresh_pass1_state(self) -> Any:
        """In a forked worker, before its first file: put empty Pass-1 state
        on ``self`` and return it, so that what the worker's files add to it
        can be sent back. Called only when :meth:`forks_pass1`. The default
        (``None``, nothing kept) is right for an analyzer whose Pass 1 keeps
        nothing between files: one that keeps no state at all, or one that
        declares its Pass-1 state empty and keeps tables only in Pass 2
        (OCaml and Groovy, through :attr:`pass2_file_tables`)."""
        return None

    def merge_pass1_state(self, state: Any) -> None:
        """Add one worker's Pass-1 state (:meth:`fresh_pass1_state`, filled
        by a run of consecutive files) to the run's, as Pass 1 of those files
        here would have. Called share by share, in file order. Default:
        nothing to add, the counterpart of :meth:`fresh_pass1_state`'s."""
        return None

    # -- Template methods: explicit pass-1 facts (parallel-ready Pass 2) ----

    def pass2_facts(self) -> Optional[Any]:
        """The facts of this run's Pass 1 that Pass 2 reads, as one bundle.

        Template method, called by the base loop only when
        :meth:`forks_pass2`; whether Pass 2 forks is that method's answer,
        never this one's. An analyzer whose Pass 2 does not fork has no
        bundle (``None``): its Pass 2 reads whatever it keeps on ``self``
        and runs through :meth:`extract_edges_from_file`, one file after
        another in this process.

        An analyzer whose Pass 2 forks promises three things, which are what
        let a Pass 2 file run anywhere the bundle is (a forked worker
        included) and still give a serial run's output:

        1. :meth:`extract_file_edges` reads cross-file facts from the bundle
           and the arguments the base loop passes, never from state another
           file's Pass 2 writes;
        2. everything Pass 2 of a file leaves behind besides its edges and
           usage contexts comes back as that file's *effects*, and
           :meth:`merge_file_effects` folds them into the run, file by file
           in the order of the files;
        3. whatever else Pass 2 changes is a memo: lost with a worker, it
           is computed again, with the same answer.

        Called once, after Pass 1 and the field and method-return registries,
        before the first file of Pass 2, in this process: an override may
        also take here a step that must happen once, before Pass 2 forks
        (Scala qualifies its registries, Swift joins its extensions).

        The default is an empty bundle for an analyzer whose Pass 2 forks
        (its Pass 2 reads ``self`` as Pass 1 left it), ``None`` otherwise.
        """
        return _NO_FACTS if self.forks_pass2() else None

    def extract_file_edges(
        self,
        facts: Any,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        local_symbols: dict[str, Symbol],
        global_symbols: dict[str, Symbol],
        run: AnalysisRun,
        import_aliases: dict[str, str],
        resolver: NameResolver,
    ) -> tuple[list[Edge], Any]:
        """Pass 2 of one file for an analyzer that declares its facts
        (:meth:`pass2_facts`): the file's edges, and its effects for
        :meth:`merge_file_effects`. The arguments after ``facts`` are those
        of :meth:`extract_edges_from_file`.

        The default runs :meth:`extract_edges_from_file`; its effects are
        what the file added to the containers :attr:`pass2_file_tables`
        names (``None`` when it names none)."""
        if not self.pass2_file_tables:
            return self.extract_edges_from_file(
                tree, source, file_path, rel_path, local_symbols, global_symbols,
                run, import_aliases, resolver,
            ), None
        run_tables = [getattr(self, name) for name in self.pass2_file_tables]
        file_tables = [type(table)() for table in run_tables]
        for name, table in zip(self.pass2_file_tables, file_tables, strict=True):
            setattr(self, name, table)
        try:
            edges = self.extract_edges_from_file(
                tree, source, file_path, rel_path, local_symbols, global_symbols,
                run, import_aliases, resolver,
            )
        finally:
            for name, table in zip(self.pass2_file_tables, run_tables, strict=True):
                setattr(self, name, table)
        return edges, file_tables

    def merge_file_effects(self, facts: Any, effects: Any) -> None:
        """Fold one file's Pass 2 effects (:meth:`extract_file_edges`) into
        the run. Called for every file whose Pass 2 finished, in the order
        of the files, so a list it extends comes out in a serial run's
        order. Default: add what the file added to the containers
        :attr:`pass2_file_tables` names (nothing when it names none)."""
        if not self.pass2_file_tables:
            return
        for name, added in zip(self.pass2_file_tables, effects, strict=True):
            table = getattr(self, name)
            if isinstance(table, list):
                table.extend(added)
            else:
                table.update(added)

    # -- Field type resolution helpers --------------------------------------

    def resolve_receiver_type(
        self,
        value_node: "tree_sitter.Node",
        source: bytes,
        enclosing_type: str | None,
    ) -> str | None:
        """Resolve a self.field receiver chain to its type name.

        Uses ``_field_type_registry`` (set by ``analyze()`` before Pass 2).
        Walks nested ``field_expression`` / ``member_expression`` nodes to
        decompose a receiver chain like ``self.app`` into segments, then
        iteratively resolves through the registry.

        Only resolves chains rooted at a ``self_keywords`` token.
        Non-self receivers return None.

        Args:
            value_node: The receiver node of a method call (e.g. the
                ``self.app`` part of ``self.app.run()``).
            source: Source bytes for extracting node text.
            enclosing_type: The type that contains this method (e.g.
                the impl target in Rust, the class name in Python).

        Returns:
            The resolved type name, or None if resolution fails at any step.
        """
        if enclosing_type is None:
            return None

        registry = getattr(self, "_field_type_registry", {})
        if not registry:
            return None

        # Decompose the receiver chain into segments.
        # e.g. self.inner.app → ["self", "inner", "app"]
        # C++: this->inner->app (field_expression uses "argument" not "value")
        segments: list[str] = []
        node = value_node
        while node.type in ("field_expression", "member_expression"):
            field_node = node.child_by_field_name("field")
            if field_node is None:
                return None
            segments.append(node_text(field_node, source))
            node = (
                node.child_by_field_name("value")
                or node.child_by_field_name("argument")
            )
            if node is None:
                return None

        # Root must be a self keyword
        root_text = node_text(node, source)
        if root_text not in self.self_keywords:
            return None

        # Segments were collected leaf-to-root; reverse to walk root-to-leaf.
        segments.reverse()

        # Walk the chain: start from enclosing_type, resolve each field step.
        current_type = enclosing_type
        for field_name in segments:
            fields = registry.get(current_type)
            if fields is None:
                return None
            next_type = fields.get(field_name)
            if next_type is None:
                return None
            current_type = next_type

        return current_type

    def resolve_var_field_chain(
        self,
        value_node: "tree_sitter.Node",
        source: bytes,
        var_types: dict[str, str],
    ) -> str | None:
        """Resolve a VARIABLE-rooted field chain to its type name.

        The sibling of :meth:`resolve_receiver_type` for the case its own
        docstring excludes: ``h.f`` where ``h`` is a parameter or local rather
        than ``self``. The field-registry walk is identical — only the root's
        type differs. ``resolve_receiver_type`` starts from ``enclosing_type``
        because a ``self`` chain is rooted in the impl/class; this starts from
        ``var_types[root]`` because a variable carries its own declared type.

        Go's own ``_resolve_field_chain`` follows the same scheme (root in
        ``var_types``, walk the field registry). The rust analyzer calls this
        to type ``h.f.write_all(..)``, recovering ``File`` from ``Holder.f``
        (WI-dizag).

        Args:
            value_node: The receiver node of a method call (e.g. the ``h.f``
                part of ``h.f.write_all()``).
            source: Source bytes for extracting node text.
            var_types: Variable name → type name, for the enclosing scope.

        Returns:
            The resolved type name, or None if the root is not a tracked
            variable or any field step misses.
        """
        registry = getattr(self, "_field_type_registry", {})
        if not registry:
            return None

        # Decompose the chain leaf-to-root, exactly as resolve_receiver_type
        # does — the two must agree on what a chain IS, so the traversal is the
        # same and only the root handling below differs. The cursor is Optional
        # because ``child_by_field_name`` is, and the ``while`` guards it.
        segments: list[str] = []
        cursor: "tree_sitter.Node | None" = value_node
        while (
            cursor is not None
            and cursor.type in ("field_expression", "member_expression")
        ):
            field_node = cursor.child_by_field_name("field")
            if field_node is None:  # pragma: no cover — always has a field
                return None
            segments.append(node_text(field_node, source))
            cursor = (
                cursor.child_by_field_name("value")
                or cursor.child_by_field_name("argument")
            )

        # The root must be a tracked variable, not self (that is the sibling's
        # job) and not another expression. A bare ``h`` with no field chain has
        # empty ``segments`` and is left to the plain var_types lookup rather
        # than answered here.
        if cursor is None or cursor.type != "identifier" or not segments:
            return None
        current_type = var_types.get(node_text(cursor, source))
        if current_type is None:
            return None

        segments.reverse()
        for field_name in segments:
            fields = registry.get(current_type)
            if fields is None:
                return None
            next_type = fields.get(field_name)
            if next_type is None:
                return None
            current_type = next_type

        return current_type

    # -- Template methods: global symbol registry --------------------------

    def register_symbol(
        self,
        symbol: Symbol,
        global_symbols: dict[str, Symbol],
    ) -> None:
        """Add a symbol to the global registry for cross-file resolution.

        Default stores by qualified name only. The ``NameResolver`` suffix
        index handles short-name lookups (e.g., ``"compute"`` →
        ``"Diff::compute"``) so individual analyzers should NOT register
        short names — doing so causes false exact matches when multiple
        types share a method name.

        The registry ``analyze()`` passes is a ``HolderRegistry``: a second
        symbol written under a name replaces the dict's value but is kept
        beside the first in ``holders``, and the shared lookup reads every
        holder, so two declarations of one name are a tie rather than the one
        registered last (WI-gizon). An override that writes into the dict
        under any key gets the same.

        Override for language-specific indexing (e.g., Go stores lists).

        Args:
            symbol: Symbol to register
            global_symbols: Mutable global registry dict
        """
        global_symbols[symbol.name] = symbol

    # -- Template methods: file discovery ------------------------------------

    def _find_source_files(self, repo_root: Path) -> Iterator[Path]:
        """Yield source files to analyze.

        Default uses ``find_files(repo_root, self.file_patterns)``.
        Override for custom filtering (e.g., F# skips Forth .fs files).

        Args:
            repo_root: Root directory of the repository.

        Yields:
            Paths to source files.
        """
        yield from find_files(repo_root, self.file_patterns)

    # -- Template methods: post-processing ---------------------------------

    def post_process(
        self,
        symbols: list[Symbol],
        edges: list[Edge],
        usage_contexts: list[UsageContext],
        run: AnalysisRun,
    ) -> tuple[list[Symbol], list[Edge], list[UsageContext]]:
        """Optional post-processing after both passes complete.

        Use for route extraction, annotation edges, or other
        cross-cutting concerns. Default is identity.

        Args:
            symbols: All symbols from Pass 1
            edges: All edges from Pass 2
            usage_contexts: All usage contexts from Pass 2
            run: Current AnalysisRun

        Returns:
            Tuple of (symbols, edges, usage_contexts), possibly modified.
        """
        return symbols, edges, usage_contexts

    # -- shape_id computation (spec §6 shape_id) -----------------------------

    _SHAPE_SKIP_TYPES: ClassVar[frozenset[str]] = SHAPE_SKIP_TYPES

    def compute_shape_id(self, node: ShapeSource) -> ShapeId:
        """The shared walker's shape of ``node`` (:func:`compute_shape_id`).

        Kept as a method for the analyzers that shape a symbol by hand where
        the shape and the docstring come from different nodes.
        """
        return compute_shape_id(node)

    # -- Parameter classification (ADR-0035 §1) ----------------------------

    # Node types that indicate variadic positional params, by grammar.
    # Languages may add to this set via _VARARGS_NODE_TYPES class attribute.
    _VARARGS_NODE_TYPES: ClassVar[frozenset[str]] = frozenset({
        "rest_pattern",          # JS/TS
        "rest_element",          # JS/TS (alternative)
        "spread_parameter",      # Java
        "splat_parameter",       # Ruby
        "variadic_parameter",    # C/C++, PHP
    })

    # Node types that indicate variadic keyword params.
    _KWARGS_NODE_TYPES: ClassVar[frozenset[str]] = frozenset({
        "hash_splat_parameter",  # Ruby
        "dictionary_splat_pattern",  # Python (tree-sitter)
    })

    # Node types that indicate default parameter values.
    _DEFAULT_NODE_TYPES: ClassVar[frozenset[str]] = frozenset({
        "assignment_pattern",    # JS/TS
        "optional_parameter",    # Ruby, TypeScript
        "default_parameter",     # Python (tree-sitter)
    })

    def classify_parameter_flags(
        self, params_node: "tree_sitter.Node",
    ) -> ArityFlags:
        """Classify a function's parameter list into ArityFlags.

        Examines the children of a tree-sitter parameter-list node to
        determine parameter count, defaults, varargs, and kwargs.

        The default implementation uses heuristic node-type matching that
        covers most C-family and scripting languages.  Override for
        languages with unusual parameter models.

        Args:
            params_node: A tree-sitter node representing the parameter list
                (e.g., ``formal_parameters``, ``parameters``, ``parameter_list``).

        Returns:
            ArityFlags with the classified values.
        """
        param_count = 0
        has_defaults = False
        has_varargs = False
        has_kwargs = False

        for child in params_node.children:
            if not child.is_named:
                continue  # skip punctuation

            node_type = child.type

            # Check for varargs/kwargs/defaults
            if node_type in self._VARARGS_NODE_TYPES:
                has_varargs = True
                param_count += 1
            elif node_type in self._KWARGS_NODE_TYPES:
                has_kwargs = True
                param_count += 1
            elif node_type in self._DEFAULT_NODE_TYPES:
                has_defaults = True
                param_count += 1
            else:
                # Regular parameter (identifier, typed_parameter, etc.)
                param_count += 1
                # Check if any child has a default value (= expr)
                for sub in child.children:
                    if not sub.is_named:
                        continue
                    if sub.type in self._DEFAULT_NODE_TYPES or sub.type == "default_value":
                        has_defaults = True
                        break

        return ArityFlags(
            param_count=param_count,
            has_defaults=has_defaults,
            has_varargs=has_varargs,
            has_kwargs=has_kwargs,
        )

    # -- stable_id computation (ADR-0035 §1) ---------------------------------

    # Node types for decorator/annotation wrappers, by grammar.
    _DECORATOR_NODE_TYPES: ClassVar[frozenset[str]] = frozenset({
        "decorator",             # Python, JS/TS
        "annotation",            # Java, Kotlin
        "attribute",             # C#, Rust
        "attribute_item",        # Rust inner
    })

    # Node types for parameter-list containers.
    _PARAMS_NODE_TYPES: ClassVar[frozenset[str]] = frozenset({
        "parameters",            # Python, Ruby
        "formal_parameters",     # Java, JS/TS
        "parameter_list",        # C, C++, C#
        "function_parameters",   # Rust
    })

    def _file_anchor(self, rel_path: str) -> StableId:
        """The file-identity value folded into ``containing_stable_id`` for this
        analyzer's file-resident symbols (WI-bokab).

        Returns ``make_file_stable_id(self.lang, normalize_path(rel_path))`` — the same
        value the file Symbol's own stable_id carries (``populate_kind_stable_ids``
        computes it from the normalized repo-relative path), so a child symbol's anchor
        byte-matches its file node. ``rel_path`` MUST be repo-relative; folding an
        absolute path would make the stable_id location-dependent (WI-bokab's
        smoke test guards against this).
        """
        return make_file_stable_id(self.lang, normalize_path(rel_path))

    def compute_stable_id(
        self,
        node: "tree_sitter.Node",
        kind: str,
        containing_stable_id: str = "",
        *,
        name: str = "",
        qualified_name: str = "",
        occurrence_index: int = 0,
        file_stable_id: str = "",
    ) -> StableId:
        """Compute an untyped-tier stable_id for a function/class/method node.

        Delegates to :func:`assemble_stable_id` — the single untyped-tier
        formula (ADR-0035 §1)::

            sha256({kind}:{param_count}:{arity_flags}:{decorators}
                   :{containing_stable_id}:{name}:{qualified_name}:{occurrence_index}
                   [:async])

        Interface shape alone does not distinguish, e.g., many zero-parameter
        functions in one file or tests with empty bodies, so `name` and
        `qualified_name` are included (INV-tazaj). That gives a
        structural-identity-within-a-rename-scope guarantee: stable_id
        survives BODY edits but NOT rename or move.

        Args:
            node: Tree-sitter node for the symbol's definition.
            kind: Symbol kind (``"function"``, ``"method"``, ``"class"``).
            containing_stable_id: Stable ID of the enclosing scope (class or
                module).  Empty string for top-level definitions.
            name: Symbol's local name (e.g., ``"poll_ci"``). Defaults to
                empty; callers should pass it for uniqueness.
            qualified_name: Dotted full-qualified name (e.g.,
                ``"module.Class.method"``). Defaults to empty when the
                analyzer does not compute one at stable_id time.
            file_stable_id: File-identity anchor (WI-bokab; see
                :meth:`_file_anchor`). When ``containing_stable_id`` is empty,
                this is folded into the containing slot so same-named symbols in
                different files hash distinctly. An explicit ``containing_stable_id``
                wins. Pass ``file_stable_id=self._file_anchor(rel_path)``.

        Returns:
            Stable ID in ``hgstableid<N>:{16-hex-chars}`` format.
        """
        # Fold the declaring file's identity for file-resident symbols lacking
        # an enclosing-scope containing id (WI-bokab). Tree-sitter producers
        # carry scope in qualified_name and pass no containing id.
        if not containing_stable_id and file_stable_id:
            containing_stable_id = file_stable_id

        # 1. Extract parameter arity
        params_node = self._find_params_node(node)
        if params_node is not None:
            flags = self.classify_parameter_flags(params_node)
        else:
            flags = ArityFlags(
                param_count=0,
                has_defaults=False,
                has_varargs=False,
                has_kwargs=False,
            )

        # 2. Extract decorator/annotation names
        decorators = self._extract_decorator_names(node)
        decorators_str = ",".join(sorted(decorators))

        # 3. Hash via the shared formula (ADR-0035 §1); an async
        # declaration's marker is read from the node itself.
        return assemble_stable_id(
            kind,
            flags.param_count,
            flags.as_flags_str(),
            decorators_str,
            containing_stable_id,
            name,
            qualified_name,
            occurrence_index,
            is_async=declares_async(node),
            names_are_content=self.lang in CONTENT_NAME_LANGUAGES,
        )

    def _find_params_node(
        self, node: "tree_sitter.Node",
    ) -> "tree_sitter.Node | None":
        """Find the parameter-list child of a definition node.

        Searches immediate children for a node whose type is in
        ``_PARAMS_NODE_TYPES``.  Returns ``None`` for class definitions
        or nodes without parameter lists.
        """
        for child in node.children:
            if child.type in self._PARAMS_NODE_TYPES:
                return child
        return None

    def _extract_decorator_names(
        self, node: "tree_sitter.Node",
    ) -> list[str]:
        """Extract decorator/annotation names from a definition node.

        Looks at the node's parent (if available) or siblings for
        decorator nodes.  Returns a list of plain decorator names
        (without arguments or module paths).

        The default implementation looks for decorator children preceding
        the definition node.  Override for grammars where decorators are
        structured differently.
        """
        names: list[str] = []
        # Some grammars nest decorators as children of the definition node
        # (e.g., Python's decorated_definition → decorator* + definition).
        # Others make them siblings. Check children first.
        for child in node.children:
            if child.type in self._DECORATOR_NODE_TYPES:
                name = self._decorator_node_name(child)
                if name:
                    names.append(name)
        return names

    def _decorator_node_name(
        self, decorator_node: "tree_sitter.Node",
    ) -> str:
        """Extract the plain name from a single decorator/annotation node.

        Walks the decorator's children to find the identifier.  Handles
        both simple (``@foo``) and call (``@foo(arg)``) forms.
        """
        for child in decorator_node.children:
            if child.type == "identifier":
                return child.text.decode("utf-8", errors="replace") if child.text else ""
            # Dotted path: @module.decorator → take last segment
            if child.type in ("attribute", "dotted_name"):
                # Find the last identifier in the chain
                last_ident = ""
                for sub in child.children:
                    if sub.type == "identifier":
                        last_ident = sub.text.decode("utf-8", errors="replace") if sub.text else ""
                if last_ident:
                    return last_ident
            # Call form: @decorator(args) → look inside the call
            if child.type == "call":
                return self._decorator_node_name(child)
        return ""

    # -- Main analysis method (the two-pass loop) --------------------------

    def analyze(
        self,
        repo_root: Path,
        max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Run the full two-pass analysis.

        This method orchestrates the entire analysis pipeline:
        1. Check grammar availability
        2. Initialize parser and AnalysisRun
        3. Pass 1: extract symbols from each file
        4. Build global symbol registry
        5. Pass 2: extract edges from each file
        6. Pass 2b: extract usage contexts
        7. Post-process
        8. Assemble and return AnalysisResult

        Args:
            repo_root: Root directory of the repository
            max_files: Optional limit on files to process

        Returns:
            AnalysisResult with symbols, edges, usage_contexts, and run.
        """
        start_time = time.time()
        effective_pass_id = self.pass_id or make_pass_id(self.lang)
        run = AnalysisRun.create(
            pass_id=effective_pass_id,
            version=PASS_VERSION,
            pass_version=self.pass_version,
        )

        return self._analyze_body(repo_root, max_files, run, start_time)

    def _analyze_body(
        self,
        repo_root: Path,
        max_files: Optional[int],
        run: AnalysisRun,
        start_time: float,
    ) -> AnalysisResult:
        """Inner ``analyze()`` body that does the actual work.

        ``analyze()`` only creates the ``AnalysisRun`` and start time and
        hands them here, so it stays a thin seam where per-call wiring (such
        as instrumentation) can go without touching any analyzer."""
        effective_pass_id = self.pass_id or make_pass_id(self.lang)
        # Stamp pass_version from the concrete analyzer subclass's module
        # hash when the subclass hasn't set one explicitly; otherwise every
        # TreeSitterAnalyzer subclass inherits the empty default (INV-gizik).
        # Mirrors the linker-side stamping in
        # linkers/registry.py:_stamp_pass_version.
        if not run.pass_version:
            try:
                run.pass_version = compute_pass_version(type(self))
            except Exception:  # pragma: no cover - defensive
                pass

        # Extend the default ``{"name": "python", "version": <host>}``
        # toolchain with tree-sitter library / grammar-pack version info
        # when this analyzer is grammar-backed. Not every analyzer runs
        # purely on the host Python interpreter; the toolchain field must
        # reflect the actual dependency chain that produced the analysis
        # (INV-nihug).
        try:
            self._extend_toolchain(run)
        except Exception:  # pragma: no cover - defensive
            pass

        # Replace the default empty-config fingerprint (sha256 of ``{}``,
        # identical for every run) with a derived per-analyzer fingerprint
        # (INV-lidul).
        try:
            self._stamp_config_fingerprint(run)
        except Exception:  # pragma: no cover - defensive
            pass

        # 1. Check grammar availability
        if not self._check_grammar_available():
            # Name the distribution to install when it is known (WI-gidid,
            # WI-pakof). The warning is NOT appended to ``run.warnings``: a
            # skipped pass's run is discarded
            # (``all_analyzers.collect_analyzer_result`` appends only an
            # unskipped run), so that write would reach no consumer. The skip
            # entry's reason carries the same fact.
            distribution = type(self).grammar_distribution()
            install = (
                f"Install {distribution}." if distribution
                else "Install the required tree-sitter grammar package."
            )
            msg = f"{self.lang} analysis skipped: grammar not available. {install}"
            warnings.warn(msg, UserWarning, stacklevel=2)
            run.duration_ms = int((time.time() - start_time) * 1000)
            return AnalysisResult(
                run=run,
                skipped=True,
                skip_reason=f"{self.lang} tree-sitter grammar not available",
                skip_reason_code=DEPENDENCY_UNAVAILABLE,
            )

        # 2. Initialize parser
        parser = self._create_parser()

        # 3. Pass 1: Extract symbols from all files
        # Cache source bytes per file so Pass 2 can reuse them without
        # re-reading from disk.  The tuple stores (analysis, aliases, source).
        file_analyses: dict[Path, tuple[FileAnalysis, dict[str, str], bytes]] = {}
        files_analyzed = 0
        files_skipped = 0

        # Listed first, so the heartbeat has a total; under ``max_files`` the
        # loop may stop early, so the generator is kept and the total is not
        # counted rather than overstated.
        source_files: Any = self._find_source_files(repo_root)
        if max_files is None:
            source_files = list(source_files)
        stage_begin(
            "pass 1/2 symbols",
            source_files if isinstance(source_files, list) else None,
        )
        # Pass 1 in forked workers, when ``forks_pass1()`` and the run is
        # over every file; None to read every file here.
        shares = (
            self._pass1_in_workers(parser, source_files, repo_root, run, effective_pass_id)
            if self.forks_pass1() and isinstance(source_files, list) else None
        )
        if shares is None:
            for source_file in source_files:
                if max_files is not None and files_analyzed >= max_files:
                    break
                entry = self._pass1_file(
                    parser, source_file, repo_root, run, effective_pass_id,
                )
                if entry is None:
                    files_skipped += 1
                    continue
                file_analyses[source_file] = entry
                files_analyzed += 1
        else:
            # Each share is a run of consecutive files; their state and their
            # entries are added share by share, in file order, so every list
            # the state keeps comes out as a serial run's.
            for (start, stop), share in shares:
                if share is None:
                    # Its worker failed: the share is read here, into the
                    # run's own state, at its place in the order (and
                    # counted for the heartbeat as it is read).
                    done: list[_Pass1Outcome] = [
                        (self._pass1_file(
                            parser, source_files[i], repo_root, run, effective_pass_id,
                        ), [], [])
                        for i in range(start, stop)
                    ]
                else:
                    state, done = share
                    self.merge_pass1_state(state)
                for source_file, (entry, failed, warned) in zip(
                    source_files[start:stop], done, strict=True,
                ):
                    run.failed_files.extend(failed)
                    run.warnings.extend(warned)
                    if share is not None:
                        count_step(source_file, len(entry[2]) if entry is not None else 0)
                    if entry is None:
                        files_skipped += 1
                        continue
                    file_analyses[source_file] = entry
                    files_analyzed += 1
        stage_end()

        # 4. Build global symbol registry. A HolderRegistry answers as a plain
        # dict (the last symbol written under a name) and also keeps every
        # holder, so the shared lookup sees a name two declarations hold as a
        # tie rather than the survivor of an overwrite (WI-gizon).
        global_symbols: dict[str, Symbol] = HolderRegistry()
        for analysis, _, _source in file_analyses.values():
            for symbol in analysis.symbols:
                self.register_symbol(symbol, global_symbols)

        # 4b. Aggregate class field types from all files for Pass 2.
        # Subclasses populate FileAnalysis.class_field_types during Pass 1;
        # here we merge them into a single registry keyed by class/struct name.
        field_type_registry: dict[str, dict[str, str]] = {}
        for analysis, _, _source in file_analyses.values():
            for class_name, fields in analysis.class_field_types.items():
                if class_name not in field_type_registry:
                    field_type_registry[class_name] = {}
                for fname, ftype in fields.items():
                    field_type_registry[class_name].setdefault(fname, ftype)
        self._field_type_registry = field_type_registry

        # 4c. Aggregate method return-type registry across files
        # (INV-dihos / WI-kuroj / WI-titor). Mirrors field_type_registry:
        # first writer wins. Subclasses opt in by populating
        # FileAnalysis.method_return_types during Pass 1; analyzers that
        # don't (Kotlin/C#'s inline chaining handles the same use case)
        # simply leave the registry empty. Consumed in Pass 2 via
        # ``self._method_return_type_registry``.
        method_return_type_registry: dict[str, str] = {}
        for analysis, _, _source in file_analyses.values():
            for key, ret_type in analysis.method_return_types.items():
                method_return_type_registry.setdefault(key, ret_type)
        # LIBRARY rows join the same dict, AFTER the analysed ones, so a
        # declaration in the repository always beats a catalogue guess (WI-lalot). Without
        # them a receiver bound to a library call cannot be typed at all -- there
        # is no declaration in the tree to register -- and the method-kind
        # io_primitives rows that need a typed receiver are unreachable however
        # correct they are.
        for key, ret_type in load_library_signatures(self.lang).items():
            method_return_type_registry.setdefault(key, ret_type)
        self._method_return_type_registry = method_return_type_registry

        # 5. Pass 2: Extract edges and usage contexts
        # Reuses cached source bytes from Pass 1 to avoid re-reading files.
        all_symbols: list[Symbol] = []
        all_edges: list[Edge] = []
        all_contexts: list[UsageContext] = []
        resolver = self.resolver_class(global_symbols)
        facts = self.pass2_facts() if self.forks_pass2() else None

        stage_begin(
            "pass 2/2 edges", total=len(file_analyses),
            bytes_total=sum(len(entry[2]) for entry in file_analyses.values()),
        )
        items = list(file_analyses.items())
        # Pass 2 in forked workers, when ``forks_pass2()``; None to run
        # every file here. Either way the loop below adds each
        # file's results in file order, so the output is a serial run's.
        outcomes = (
            self._pass2_in_workers(
                parser, facts, items, repo_root, global_symbols, run, resolver,
            )
            if facts is not None else None
        )
        for index, (source_file, (analysis, import_aliases, source)) in enumerate(items):
            # Between-file memory safety check
            _check_memory_pressure(
                effective_pass_id, "pass 2/2 edges",
                str(source_file.relative_to(repo_root)),
            )
            count_step(source_file, len(source))
            all_symbols.extend(analysis.symbols)

            rel_path = str(source_file.relative_to(repo_root))
            outcome = outcomes[index] if outcomes is not None else None
            if outcome is not None:
                # A worker ran this file: its failed-file records and
                # warnings, then (unless it failed) its results.
                result, failed, warned = outcome
                run.failed_files.extend(failed)
                run.warnings.extend(warned)
                if result is not None:
                    edges, contexts, effects = result
                    self.merge_file_effects(facts, effects)
                    all_edges.extend(edges)
                    all_contexts.extend(contexts)
                continue
            # A file whose Pass 2 raises keeps its symbols (Pass 1 finished
            # them) and loses its edges, usage contexts and effects, all
            # added only once all are computed.
            with skipping_failed_file(run, rel_path, "edges"):
                edges, contexts, effects = self._file_edges_pass(
                    parser, facts, source_file, rel_path, analysis,
                    import_aliases, source, global_symbols, run, resolver,
                )
                if facts is not None:
                    self.merge_file_effects(facts, effects)
                all_edges.extend(edges)
                all_contexts.extend(contexts)
        stage_end()

        # Clear field + method-return-type registries to avoid stale
        # data across runs (mirrors the WI-kuroj cleanup pattern).
        self._field_type_registry = {}
        self._method_return_type_registry = {}
        self._current_file_symbols = None

        # 7. Post-process
        declared = list(all_symbols)
        all_symbols, all_edges, all_contexts = self.post_process(
            all_symbols, all_edges, all_contexts, run,
        )

        # 8. Assemble result
        run.files_analyzed = files_analyzed
        run.files_skipped = files_skipped
        claim_declaration_silence(run, declared, all_symbols, all_edges)
        run.duration_ms = int((time.time() - start_time) * 1000)

        return AnalysisResult(
            symbols=all_symbols,
            edges=all_edges,
            usage_contexts=all_contexts,
            run=run,
        )

    def _pass1_file(
        self,
        parser: "tree_sitter.Parser",
        source_file: Path,
        repo_root: Path,
        run: AnalysisRun,
        effective_pass_id: str,
    ) -> Optional[tuple[FileAnalysis, dict[str, str], bytes]]:
        """Pass 1 of one file as the loop runs it: the memory check, the
        read (an ``OSError`` is recorded and skips the file), the step count,
        then :meth:`_file_symbols_pass` inside ``skipping_failed_file``.
        ``None`` for a skipped file."""
        rel_path = str(source_file.relative_to(repo_root))
        # Memory safety: check between files to catch pressure early
        _check_memory_pressure(effective_pass_id, "pass 1/2 symbols", rel_path)
        try:
            source = source_file.read_bytes()
        except OSError as e:
            run.record_failed_file(rel_path, f"OSError: {e}")
            return None
        count_step(source_file, len(source))
        entry = None
        with skipping_failed_file(run, rel_path, "symbols"):
            entry = self._file_symbols_pass(
                parser, source, source_file, rel_path, run, effective_pass_id,
            )
        return entry

    def _pass1_in_workers(
        self,
        parser: "tree_sitter.Parser",
        source_files: list[Path],
        repo_root: Path,
        run: AnalysisRun,
        effective_pass_id: str,
    ) -> "Optional[list[tuple[tuple[int, int], Optional[tuple[Any, list[_Pass1Outcome]]]]]]":
        """Pass 1 of ``source_files`` in forked workers (``forked_workers``),
        for an analyzer that declares its Pass-1 state; ``None`` when one
        worker is all ``worker_count`` allows.

        The files are cut into one run of consecutive files per worker, of
        about equal bytes. A worker installs fresh Pass-1 state
        (:meth:`fresh_pass1_state`), runs :meth:`_pass1_file` on each of its
        files and sends back that state and, per file, its entry (``None``
        when skipped) with the failed-file records and warnings the file
        added to its copy of ``run``. Since a worker's files are consecutive,
        merging the states share by share keeps a serial run's order. Each
        slot of the result is a share's ``(start, stop)`` and what its worker
        sent, or ``None`` where the worker failed.
        """
        workers = worker_count(len(source_files))
        if workers <= 1:
            return None
        sizes = []
        for path in source_files:
            try:
                sizes.append(path.stat().st_size)
            except OSError:
                sizes.append(0)
        ranges = _contiguous_shares(sizes, workers)

        def work(k: int) -> tuple[Any, list[_Pass1Outcome]]:  # pragma: no cover - runs in a fork
            state = self.fresh_pass1_state()
            done: list[_Pass1Outcome] = []
            start, stop = ranges[k]
            for source_file in source_files[start:stop]:
                failed_at, warned_at = len(run.failed_files), len(run.warnings)
                entry = self._pass1_file(parser, source_file, repo_root, run, effective_pass_id)
                done.append((entry, run.failed_files[failed_at:], run.warnings[warned_at:]))
            return state, done

        return list(zip(ranges, fork_map(work, len(ranges)), strict=True))

    def _file_symbols_pass(
        self,
        parser: "tree_sitter.Parser",
        source: bytes,
        source_file: Path,
        rel_path: str,
        run: AnalysisRun,
        effective_pass_id: str,
    ) -> tuple[FileAnalysis, dict[str, str], bytes]:
        """Pass 1 of one file: parse, extract its symbols, stamp their shape
        ids and docstrings, read its import aliases. Returns what Pass 2
        reads back (``_analyze_body`` keeps it only when this returns, so a
        file that raises adds no symbol)."""
        source, tree = self.parse_source(parser, source)
        record_partial_parse(run, rel_path, tree)

        analysis = self.extract_symbols_from_file(
            tree, source, source_file, rel_path, run
        )

        # Optional: create file-level symbol
        if self.create_file_symbols:
            file_sym = Symbol(
                id=make_file_id(self.lang, rel_path),
                name=rel_path,
                kind="file",
                language=self.lang,
                path=rel_path,
                # Full-file span (WI-sijug): mirror bash.py / js_ts.py so the file
                # node fingerprints its real structure, not just line 1 (a shebang or
                # comment there filters to empty → a needless null). ``tree`` is parsed
                # above; end_point[0] is 0-indexed, so +1 gives the last 1-based line.
                span=Span(
                    start_line=1, start_col=0,
                    end_line=tree.root_node.end_point[0] + 1, end_col=0,
                ),
                origin=effective_pass_id,
                origin_run_id=run.execution_id,
            )
            analysis.symbols.insert(0, file_sym)

        # shape_id (spec §6 shape_id) and docstring for symbols with nodes
        stamp_shape_ids(analysis)
        if analysis.node_for_symbol:
            sym_by_id: dict[str, Symbol] = {s.id: s for s in analysis.symbols}
            for sym_id, ts_node in analysis.node_for_symbol.items():
                sym = sym_by_id.get(sym_id)
                if sym is not None and sym.docstring is None:
                    sym.docstring = extract_doc_comment(
                        ts_node, source, name=sym.name)

        # Fallback: populate docstrings for symbols without node_for_symbol
        # by finding their tree-sitter nodes via position matching.
        populate_docstrings_from_tree(tree.root_node, source, analysis.symbols)

        # Extract import aliases for Pass 2
        import_aliases = self.get_import_aliases(tree, source)
        analysis.release_tree_nodes()
        return analysis, import_aliases, source

    def _pass2_in_workers(
        self,
        parser: "tree_sitter.Parser",
        facts: Any,
        items: "list[tuple[Path, tuple[FileAnalysis, dict[str, str], bytes]]]",
        repo_root: Path,
        global_symbols: dict[str, Symbol],
        run: AnalysisRun,
        resolver: NameResolver,
    ) -> "Optional[list[Optional[_Pass2Outcome]]]":
        """Pass 2 of ``items`` in forked workers (``forked_workers``), for an
        analyzer that declares its Pass-1 facts; ``None`` when one worker is
        all ``worker_count`` allows.

        Worker ``k`` takes every ``n``-th file from the ``k``-th, so each
        gets headers and sources alike, and runs :meth:`_file_edges_pass`
        on each inside ``skipping_failed_file``, as the serial loop does.
        It sends back, per file, its results (``None`` for a file that
        raised) and the failed-file records and warnings that file added to
        its copy of ``run``. The result has one slot per file: the file's
        outcome, or ``None`` where its worker failed, which the caller then
        runs itself. Only the file order of the caller's loop decides the
        order of edges, effects and records, never which worker finished
        first.
        """
        def work(
            item: "tuple[Path, tuple[FileAnalysis, dict[str, str], bytes]]",
        ) -> "Optional[tuple[list[Edge], list[UsageContext], Any]]":  # pragma: no cover - runs in a fork
            source_file, (analysis, import_aliases, source) = item
            rel_path = str(source_file.relative_to(repo_root))
            result = None
            with skipping_failed_file(run, rel_path, "edges"):
                result = self._file_edges_pass(
                    parser, facts, source_file, rel_path, analysis,
                    import_aliases, source, global_symbols, run, resolver,
                )
            return result

        return files_in_workers(items, work, run)

    def _file_edges_pass(
        self,
        parser: "tree_sitter.Parser",
        facts: Optional[Any],
        source_file: Path,
        rel_path: str,
        analysis: FileAnalysis,
        import_aliases: dict[str, str],
        source: bytes,
        global_symbols: dict[str, Symbol],
        run: AnalysisRun,
        resolver: NameResolver,
    ) -> tuple[list[Edge], list[UsageContext], Any]:
        """Pass 2 of one file: parse, extract its edges, annotate their
        dataflow, extract its usage contexts. Returns the edges, the
        contexts and, for an analyzer that declares its Pass-1 facts
        (``facts`` not ``None``), the file's effects, which the caller
        merges (:meth:`merge_file_effects`)."""
        _, tree = self.parse_source(parser, source)
        self._current_file_symbols = analysis.symbols
        if isinstance(resolver, NameResolver):
            # The own-file step of the shared lookup (WI-gizon): every
            # form a symbol's path takes while analyzers run.
            resolver.current_file = (str(source_file), rel_path)
        effects: Any = None
        if facts is None:
            edges = self.extract_edges_from_file(
                tree, source, source_file, rel_path,
                analysis.symbol_by_name, global_symbols, run,
                import_aliases, resolver,
            )
        else:
            edges, effects = self.extract_file_edges(
                facts, tree, source, source_file, rel_path,
                analysis.symbol_by_name, global_symbols, run,
                import_aliases, resolver,
            )
        # ADR-0015 Tier 1: automatic dataflow annotation from AST context
        df_config = get_dataflow_config(self.lang)
        if df_config is not None:
            edges = annotate_dataflow(edges, tree, source, df_config)

        # 6. Usage contexts
        contexts = self.extract_usage_contexts_from_file(
            tree, source, source_file, analysis.symbol_by_name,
        )
        return edges, contexts, effects

    # -- Registration helper -----------------------------------------------

    def as_registered_analyzer(self) -> "Callable[..., AnalysisResult]":
        """Return a function suitable for use with @register_analyzer.

        Returns a function with signature
        ``(repo_root: Path, max_files: int | None = None) -> AnalysisResult``
        that delegates to ``self.analyze()``.

        Example::

            _analyzer = GoAnalyzer()

            @register_analyzer("go", priority=50)
            def analyze_go(repo_root, max_files=None):
                return _analyzer.analyze(repo_root, max_files)

            # Or equivalently:
            analyze_go = register_analyzer("go")(_analyzer.as_registered_analyzer())

        Returns:
            A callable that wraps ``self.analyze()``.
        """

        def analyze_fn(
            repo_root: Path, max_files: Optional[int] = None
        ) -> AnalysisResult:
            return self.analyze(repo_root, max_files)

        return analyze_fn
