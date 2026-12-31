# SPDX-License-Identifier: AGPL-3.0-or-later
"""YAML-driven dataflow classification for edges (ADR-0015).

Provides declarative dataflow annotation on edges using YAML pattern files.
Instead of hardcoding read/write classification in each analyzer, patterns
are externalized to YAML files that map tree-sitter AST node types to
access modes (read, write, mutate, delete).

How It Works
------------
1. Each language has a dataflow YAML (e.g., dataflow_patterns/python.yaml)
   defining which AST node types represent assignments, deletions, returns and borrows.
2. ``annotate_dataflow()`` takes a batch of edges and a parsed AST tree,
   finds the AST node at each edge's line, looks up the node type in the
   language config, and stamps ``access_mode`` into the edge's ``meta`` dict.
   Python (py.py) uses the parallel ``annotate_dataflow_ast()`` entry point,
   which walks the CPython ``ast`` instead of a tree-sitter tree and applies
   the same ``library_patterns`` fallback.
3. Edges that already have ``access_mode`` set (by a linker — Tier 2) are
   skipped, implementing the precedence rule: explicit beats automatic.
4. ``scan_library_patterns()`` matches regex patterns from the
   ``library_patterns`` YAML section against source text, returning
   structured DataflowSite objects for library-specific read/write sites.
5. ``get_dataflow_config()`` appends two more channels of ``library_patterns``
   rows after the built-in ones, and reads nothing else from either. First
   come shipped companion files that name the language on their ``language:``
   line and declare ``provenance: community`` (ADR-0061, e.g.
   ``python-pyyaml.yaml``). Then come the files of the user's
   ``dataflow_patterns.d/`` channel whose file name or ``language:`` line names
   the language (ADR-0047 ruling 10). Where several rows match one line, the
   annotators keep the strongest mode (write, mutate, delete, read, in that
   order) whichever file it came from, so a user row can add a match or raise
   a shipped row's mode, and cannot lower one. A malformed user file raises
   ``CatalogueError`` (exit 2); it is not skipped.
6. Both annotators skip the edge types that ADR-0038 ruling 2 declares N/A for
   ``access_mode`` (``is_access_mode_not_applicable``), such as
   ``instantiates`` and the structural types.

Two-Tier Model (ADR-0015 §5)
-----------------------------
- **Tier 1 (automatic):** Intra-language edges annotated via AST node lookup,
  only for a language that has a ``dataflow_patterns/<language>.yaml``
  (``get_dataflow_config`` returns None otherwise). The ``TreeSitterAnalyzer``
  hook in ``analyze/base.py`` applies it to every analyzer that runs the base's
  Pass 2. Analyzers that run their own edge pass (C#, Go, Java, JS/TS, Kotlin,
  Lua, PHP, Ruby) call ``annotate_dataflow`` directly, and ``py.py`` calls
  ``annotate_dataflow_ast``.
- **Tier 2 (explicit):** Linker edges that write to a channel, annotated by the
  linker itself via ``Edge.create(access_mode=..., channel=...)``. An FFI-bridge
  linker sets no ``access_mode``; the direction key is ``data_direction``
  (ADR-0038 ruling 3). ``annotate_dataflow()`` skips an edge that already has
  ``access_mode``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Container, Dict, List, Optional, Tuple, TYPE_CHECKING

from . import kept_work
from .ast_walk import walk_module
from .axis_meta_keys import is_access_mode_not_applicable
from .tree_walk import iter_tree_with_context
from .yaml_catalogs import reject_unknown_keys, safe_load_once

if TYPE_CHECKING:
    from .ir import Edge


@dataclass
class DataflowSite:
    """A source location where a dataflow access (read/write/mutate/delete) occurs.

    Produced by ``scan_library_patterns()`` for library-specific patterns
    that can't be detected from AST structure alone (e.g., Yjs .set(),
    Kafka producer.send()).
    """

    access_mode: str
    line: int
    channel: Optional[str] = None


@dataclass
class DataflowConfig:
    """Parsed dataflow YAML configuration for a single language.

    Each section maps tree-sitter node types to access mode rules.
    The ``library_patterns`` section defines regex-based patterns for
    library-specific dataflow detection.  The ``returns`` section maps
    return/yield node types to ``"read"`` (the function reads/produces
    a value).
    """

    language: str
    assignments: List[Dict[str, Any]] = field(default_factory=list)
    deletions: List[Dict[str, Any]] = field(default_factory=list)
    borrows: List[Dict[str, Any]] = field(default_factory=list)
    returns: List[Dict[str, Any]] = field(default_factory=list)
    library_patterns: List[Dict[str, Any]] = field(default_factory=list)

    def build_node_type_map(self) -> Dict[str, str]:
        """Build a simple lookup from tree-sitter node_type to access_mode.

        Returns a dict mapping node_type strings to the primary access mode
        for that node type.  For assignment rules with both write and read
        sides, this returns the write/mutate side (use
        ``build_positional_map`` for position-aware classification).
        """
        result: Dict[str, str] = {}
        for rule in self.assignments:
            node_type = rule.get("node_type", "")
            if "write" in rule:
                result[node_type] = "write"
            elif "mutate" in rule:
                result[node_type] = "mutate"
            elif "read" in rule:
                result[node_type] = "read"
        for rule in self.deletions:
            node_type = rule.get("node_type", "")
            result[node_type] = "delete"
        for rule in self.returns:
            node_type = rule.get("node_type", "")
            if node_type and node_type not in result:
                result[node_type] = "read"
        for rule in self.borrows:
            node_type = rule.get("node_type", "")
            if "mutate_if" in rule:
                result[node_type] = "mutate"
            elif "read_if" in rule:
                result[node_type] = "read"
        return result

    def build_positional_map(self) -> Dict[str, Dict[str, str]]:
        """Build a lookup from node_type to child-field-based access modes.

        Assignment rules with both write and read sides (e.g.,
        ``{node_type: assignment, write: left, read: right}``) produce
        positional maps like ``{"assignment": {"left": "write", "right": "read"}}``.

        Non-positional rules (deletions, returns, borrows) produce
        a single ``_default`` key: ``{"delete_statement": {"_default": "delete"}}``.
        """
        result: Dict[str, Dict[str, str]] = {}
        for rule in self.assignments:
            node_type = rule.get("node_type", "")
            if not node_type:
                continue
            child_modes: Dict[str, str] = {}
            for key, val in rule.items():
                if key == "node_type":
                    continue
                # key is the access mode, val is the child field name
                # e.g., {"write": "left", "read": "right"}
                if key in ("write", "read", "mutate", "delete"):
                    child_modes[val] = key
            if child_modes:
                result[node_type] = child_modes
        for rule in self.deletions:
            node_type = rule.get("node_type", "")
            if node_type:
                result[node_type] = {"_default": "delete"}
        for rule in self.returns:
            node_type = rule.get("node_type", "")
            if node_type:
                result[node_type] = {"_default": "read"}
        for rule in self.borrows:
            node_type = rule.get("node_type", "")
            if not node_type:
                continue
            if "mutate_if" in rule:
                result[node_type] = {"_default": "mutate"}
            elif "read_if" in rule:
                result[node_type] = {"_default": "read"}
        return result


#: WI-hapon: the keys :func:`load_dataflow_config` reads from a shipped file.
#: ``provenance`` / ``retrieved`` feed the ADR-0061 tier.
_FILE_KEYS: frozenset[str] = frozenset({
    "provenance", "language", "retrieved", "assignments", "returns",
    "deletions", "borrows", "library_patterns",
})
_LIBRARY_PATTERN_KEYS: frozenset[str] = frozenset({
    "match", "access_mode", "channel", "channel_from",
})


def load_dataflow_config(yaml_path: Path) -> DataflowConfig:
    """Load a dataflow YAML file and return a DataflowConfig.

    Args:
        yaml_path: Path to a dataflow YAML file.

    Returns:
        Parsed DataflowConfig with all sections populated.

    Raises:
        ValueError: If the YAML is missing the required 'language' field.
    """
    with open(yaml_path) as f:
        data = safe_load_once(f.read()) or {}

    language = data.get("language")
    if not language:
        raise ValueError(f"Dataflow YAML {yaml_path} missing required 'language' field")
    # WI-hapon: a key nothing reads is refused. The ``calls:`` section was
    # read into ``DataflowConfig.calls`` and no shipped file produced it, so
    # it was deleted rather than kept as a section that looks supported.
    reject_unknown_keys(
        data, _FILE_KEYS, origin=f"Dataflow YAML {yaml_path}", where="top-level",
        error=ValueError,
    )
    for row in data.get("library_patterns") or []:
        if isinstance(row, dict):
            reject_unknown_keys(
                row, _LIBRARY_PATTERN_KEYS, origin=f"Dataflow YAML {yaml_path}",
                where="library_patterns row", error=ValueError,
            )

    return DataflowConfig(
        language=language,
        assignments=data.get("assignments", []),
        deletions=data.get("deletions", []),
        borrows=data.get("borrows", []),
        returns=data.get("returns", []),
        library_patterns=data.get("library_patterns", []),
    )


# Module-level cache for loaded configs, keyed by language name.
_config_cache: Dict[str, Optional[DataflowConfig]] = {}

# Default directory for built-in dataflow YAMLs (sibling to frameworks/).
# Named dataflow_patterns/ (not dataflow/) to avoid shadowing this module.
_DATAFLOW_DIR = Path(__file__).parent / "dataflow_patterns"


def get_dataflow_config(language: str) -> Optional[DataflowConfig]:
    """Get the dataflow config for a language, loading from YAML if needed.

    Looks for a YAML file at ``<package>/dataflow_patterns/<language>.yaml``.
    Returns None if no config exists for the language. Caches results
    so each YAML is loaded at most once per process.

    Args:
        language: Language name (e.g., "python", "javascript", "rust").

    Returns:
        DataflowConfig if a YAML exists, None otherwise.
    """
    kept_work.used(get_dataflow_config, language)
    if language in _config_cache:
        return _config_cache[language]

    with kept_work.filling(get_dataflow_config, language):
        yaml_path = _DATAFLOW_DIR / f"{language}.yaml"
        if yaml_path.is_file():
            config = load_dataflow_config(yaml_path)
            config = _with_community_library_patterns(language, config)
            _config_cache[language] = _with_user_library_patterns(language, config)
        else:
            _config_cache[language] = None

    return _config_cache[language]


def _with_community_library_patterns(
    language: str, config: DataflowConfig,
) -> DataflowConfig:
    """Append the shipped COMMUNITY ``library_patterns`` rows for ``language``.

    ADR-0061: a file has one tier, and ``<language>.yaml`` is built-in, so it
    may name only the standard library. A row anchored on a third-party module
    (``\\byaml\\.dump\\(``) lives in a companion file that names its language on
    its ``language:`` line and declares ``provenance: community``. Only its
    ``library_patterns`` are read, by the same reasoning that scopes the user
    channel below: the grammar rows belong to the language.

    Appended after the built-in rows and before the user's. Both consumers
    resolve a line that several rows match by mode priority, not by row order,
    so where the rows sit changes nothing about what they classify.
    """
    from .yaml_catalogs import declares_community

    extra: "List[Dict[str, Any]]" = []
    for path in sorted(_DATAFLOW_DIR.glob("*.yaml")):
        if path.stem == language:
            continue
        data = safe_load_once(path.read_text(encoding="utf-8")) or {}
        if data.get("language") != language or not declares_community(data):
            continue
        extra.extend(data.get("library_patterns") or [])
    if not extra:
        return config
    return replace(config,
                   library_patterns=[*config.library_patterns, *extra])


def _with_user_library_patterns(
    language: str, config: DataflowConfig,
) -> DataflowConfig:
    """Append the user's ``library_patterns`` rows, and ONLY those.

    ADR-0047 ruling 10 (WI-sofov). This family is MIXED, and the channel is
    section-scoped for a reason that matters. The grammar section (node types,
    field names) is internal by the same argument that keeps ``cfg_nodes``
    internal: a user cannot know better than the grammar, and a wrong row
    silently breaks the CFG, which silently breaks the taint walk. But
    ``library_patterns`` rows are regexes over call SYNTAX, matched by method
    name regardless of receiver type -- a claim about libraries and idioms,
    which a user with an in-house collection type can legitimately extend.

    So a user file's ``library_patterns`` are read and everything else in it is
    ignored. Granting the whole file would hand over the grammar rules as well,
    which is the failure this scoping exists to prevent -- and ignoring rather
    than refusing keeps a user file that also carries grammar keys from
    breaking the run, while a test pins that those keys have no effect.

    Appended AFTER the shipped rows: ``scan_library_patterns`` takes the rows in
    order, so a user row is consulted last and can only add a match where the
    shipped rows found none. This channel widens recognition; it does not
    silence it.

    A file applies to ``language`` when its file name or its ``language:`` key
    names it, so a file whose name says nothing about the language (one a tool
    installed under a name of its own) is read too. The user's own rows come
    before the rows of files that declare ``provenance: community`` (ADR-0061):
    where both match a call, the user's row is the one consulted first.
    """
    from .catalogue_home import user_channel_files
    from .yaml_catalogs import CatalogueError, declares_community, read_catalogue_yaml

    extra: "List[Dict[str, Any]]" = []
    community: "List[Dict[str, Any]]" = []
    for path in user_channel_files("dataflow_patterns"):
        # Refused, not skipped: a file that does not parse, is not a mapping,
        # or whose ``library_patterns`` is not a list of rows was read as "no
        # extra rows" in silence, a narrower recognition the user never asked
        # for. CatalogueError names the file and the CLI exits 2.
        data = read_catalogue_yaml(path, what="dataflow pattern file")
        if language not in (path.stem, data.get("language")):
            continue
        rows = data.get("library_patterns") or []
        if not isinstance(rows, list) or not all(
                isinstance(row, dict) for row in rows):
            raise CatalogueError(
                f"dataflow pattern file {path}: 'library_patterns:' must be a "
                f"list of mappings."
            )
        (community if declares_community(data) else extra).extend(rows)
    extra.extend(community)
    if not extra:
        return config
    return replace(config,
                   library_patterns=[*config.library_patterns, *extra])


def _build_line_index(
    root_node: Any, positional: Container[str] = (),
) -> Dict[int, Tuple[Any, Any]]:
    """Build an index mapping 0-indexed line numbers to deepest AST nodes,
    each with the nearest node at or around it of a type in ``positional``
    (None where there is none): what a climb from the node would find, at no
    cost for a chain of calls as deep as it is long.

    Walks the entire tree once and records the deepest (last-seen) node
    for each start line. This enables O(1) lookup by line number instead
    of O(depth) per-edge in annotate_dataflow().

    For a file with N edges, this reduces total work from O(N * depth) to
    O(tree_size + N). Profiling shows _find_node_at_line accounts for ~15%
    of Java analysis time on large codebases (37K calls for killbill).

    Comment nodes are skipped (WI-likab): when a real-code node and a
    trailing comment both start on the same line — `v := compute(x)
    // godoc` — the comment is a sibling that, in DFS order, would
    overwrite the real-code entry. The dataflow positional walk would
    then run from the comment leaf, find no matching ancestor, and the
    edge would be left unannotated. Tree-sitter grammars name comment
    node types with "comment" in them (``comment``, ``line_comment``,
    ``block_comment``, ``doc_comment``), so the substring check covers
    every grammar without per-language hardcoding.
    """
    index: Dict[int, Tuple[Any, Any]] = {}
    # Pre-order, so a deeper node on a line overwrites a shallower one; the
    # walk's context is the nearest positional ancestor, and a positional
    # node is its own "around".
    for node, around in iter_tree_with_context(root_node, positional):
        node_type = node.type
        if node_type in positional:
            around = node
        # Skip comments so they don't shadow the real-code node on the same line.
        if "comment" not in node_type:
            index[node.start_point[0]] = node, around
    return index


def _classify_by_position(
    node: Any,
    parent: Any,
    child_modes: Dict[str, str],
) -> Optional[str]:
    """Classify an edge's node by its position within a parent AST node.

    Uses byte-range containment to determine which named child field of
    *parent* contains *node*, then returns the access mode for that child.

    Args:
        node: The deepest AST node at the edge's line.
        parent: The matching ancestor node (e.g., an assignment node).
        child_modes: Mapping of child-field-name → access_mode from the
            positional map.

    Returns:
        Access mode string if position resolved, None otherwise.
    """
    if "_default" in child_modes:
        return child_modes["_default"]

    # Resolve position via tree-sitter child_by_field_name
    child_by_field = getattr(parent, "child_by_field_name", None)
    if child_by_field is None:
        return None

    node_start = getattr(node, "start_byte", None)
    node_end = getattr(node, "end_byte", None)
    if node_start is None or node_end is None:
        return None

    for field_name, mode in child_modes.items():
        child = child_by_field(field_name)
        if child is None:
            continue
        child_start = getattr(child, "start_byte", None)
        child_end = getattr(child, "end_byte", None)
        if child_start is None or child_end is None:
            continue
        if child_start <= node_start and node_end <= child_end:
            return mode

    return None


def annotate_dataflow(
    edges: List["Edge"],
    tree: Any,
    source: bytes,
    config: DataflowConfig,
) -> List["Edge"]:
    """Batch-annotate edges with access_mode from AST context (Tier 1).

    For each edge, finds the AST node at the edge's line number and the
    nearest node at or above it whose type matches the language's dataflow
    config (both read in the one walk that builds ``_build_line_index``),
    then classifies the access mode.  For assignment nodes with positional
    rules (e.g., ``write: left, read: right``), the mode depends on which
    child subtree of the assignment the edge's node falls in.

    Edges that already have ``access_mode`` in their meta are skipped
    (Tier 2 precedence rule: explicit linker annotations beat automatic).

    Uses a pre-built line→node index for O(1) per-edge lookup instead of
    walking the AST for each edge.

    Args:
        edges: List of Edge objects to annotate.
        tree: Parsed tree-sitter Tree object.
        source: Source file bytes (for context, currently unused).
        config: DataflowConfig for the language.

    Returns:
        The same list of edges, with access_mode added to meta where applicable.
        Edges are modified in place and also returned for convenience.
    """
    if not edges:
        return edges

    positional_map = config.build_positional_map()

    # Pre-compute library_patterns annotations by line.  These act as a
    # per-language fallback for call edges that the AST positional rules
    # can't classify (e.g., Go method calls like ``s.Set(x)`` that live
    # inside expression statements with no assignment parent).  See
    # INV-halar.  AST positional rules take precedence — only edges that
    # the AST walk leaves unclassified consult this map.
    library_modes_by_line: dict[int, str] = {}
    if config.library_patterns:
        try:
            content = source.decode("utf-8", errors="replace")
        except (AttributeError, UnicodeDecodeError):  # pragma: no cover
            content = ""
        if content:
            for site in scan_library_patterns(content, config):
                # If multiple library_patterns match the same line,
                # prefer write/mutate/delete over read so that mutating
                # operations are not silently downgraded.
                existing = library_modes_by_line.get(site.line)
                if existing is None or _mode_priority(site.access_mode) > \
                        _mode_priority(existing):
                    library_modes_by_line[site.line] = site.access_mode

    if not positional_map and not library_modes_by_line:
        return edges

    # Build line index once for O(1) per-edge lookup
    line_index = _build_line_index(tree.root_node, positional_map)

    for edge in edges:
        # ADR-0038 ruling 2 (INV-tibob / WI-hapab): N/A edge types (instantiates
        # + the structural types) carry no access_mode — the "effect of src on
        # dst" question does not arise for a constructor call or a structural
        # edge, so the line-granular classifier must not stamp them.
        if is_access_mode_not_applicable(edge.edge_type):
            continue
        # Skip edges that already have access_mode (Tier 2 precedence)
        if edge.meta is not None and "access_mode" in edge.meta:
            continue

        access_mode: Optional[str] = None

        # First try AST positional rules at this edge's line
        target_line = edge.line - 1  # tree-sitter uses 0-indexed lines
        node, around = line_index.get(target_line, (None, None))
        if around is not None:
            access_mode = _classify_by_position(node, around, positional_map[around.type])

        # Fall back to library_patterns matched against the source line
        if access_mode is None and library_modes_by_line:
            access_mode = library_modes_by_line.get(edge.line)

        if access_mode is not None:
            if edge.meta is None:
                edge.meta = {}
            edge.meta["access_mode"] = access_mode

    return edges


# Order in which mutating modes outrank read for library_patterns
# disambiguation: write > mutate > delete > read.
_LIBRARY_PATTERN_PRIORITY = {
    "write": 4,
    "mutate": 3,
    "delete": 2,
    "read": 1,
}


def _mode_priority(mode: str) -> int:
    """Rank access modes for library_patterns conflict resolution.

    Unknown modes default to 1 (read tier) so YAML authors can introduce
    new vocabulary without crashing the annotator.
    """
    return _LIBRARY_PATTERN_PRIORITY.get(mode, 1)


def scan_library_patterns(
    content: str,
    config: DataflowConfig,
) -> List[DataflowSite]:
    """Match library-specific regex patterns against source text.

    Scans the source content for patterns defined in the config's
    ``library_patterns`` section. Each match produces a DataflowSite
    with the access mode, line number, and optional channel.

    Args:
        content: Source file content as string.
        config: DataflowConfig with library_patterns.

    Returns:
        List of DataflowSite objects for each pattern match.
    """
    if not config.library_patterns:
        return []

    sites: List[DataflowSite] = []
    lines = content.split("\n")

    for pattern_def in config.library_patterns:
        match_str = pattern_def.get("match", "")
        access_mode = pattern_def.get("access_mode", "read")
        channel = pattern_def.get("channel")
        channel_from = pattern_def.get("channel_from")

        if not match_str:
            continue

        # Use the match string as a regex pattern
        try:
            regex = re.compile(re.escape(match_str) if not _looks_like_regex(match_str) else match_str)
        except re.error:
            # Fall back to literal matching if regex is invalid
            regex = re.compile(re.escape(match_str))

        for i, line_text in enumerate(lines):
            m = regex.search(line_text)
            if m:
                site_channel = channel
                # Extract channel from capture group if channel_from is an int
                if channel_from is not None and isinstance(channel_from, int):
                    try:
                        site_channel = m.group(channel_from)
                    except (IndexError, re.error):
                        pass

                sites.append(DataflowSite(
                    access_mode=access_mode,
                    line=i + 1,  # 1-indexed
                    channel=site_channel,
                ))

    return sites


# INV-kudug: evidence types that, by their own definition, denote a READ of
# the destination — a bare-name variable read, a function-object reference, or
# a dereference of an imported module's attribute. An edge carrying one of
# these is a read even when it lands on an assignment / for / with line (it is
# the value being read — the RHS — not the target being bound), so its
# access_mode must be derived from the evidence type rather than from the
# line's statement kind.
_READ_EVIDENCE_TYPES: frozenset[str] = frozenset({
    "ast_name_read",
    "function_reference",
    "module_attribute_reference",
})


def annotate_dataflow_ast(
    edges: List["Edge"],
    tree: Any,
    source: Optional[str] = None,
    config: Optional[DataflowConfig] = None,
) -> List["Edge"]:
    """Annotate edges with access_mode using Python's ast module (Tier 1 for py.py).

    Walks the Python AST and builds a line-to-access-mode map from assignment,
    augmented assignment, delete, return, and yield statements.  For assignment
    lines, call edges are classified as ``"read"`` because the call produces a
    value consumed by the assignment (RHS), regardless of whether the
    assignment itself is a write or mutate.

    When ``source`` and ``config`` are provided, library_patterns from the
    config (e.g., ``\\.append\\(`` → write) are scanned against the source
    text and applied as a per-language fallback for edges that the AST walk
    leaves unclassified.  This is the py.py-side equivalent of the
    library_patterns wiring that ``annotate_dataflow`` does for tree-sitter
    languages — without it, PR #2733's wiring is dead code for Python and
    no Python ``.append``, ``.write``, ``.send``, etc. call edge ever gets
    an access_mode.

    Skips edges that already have access_mode (Tier 2 precedence).

    Args:
        edges: List of Edge objects to annotate.
        tree: Python ast.Module node.
        source: Optional source file text (for library_patterns scanning).
        config: Optional DataflowConfig (for library_patterns).

    Returns:
        The same list of edges with access_mode added where applicable.
    """
    import ast

    if not edges or tree is None:
        return edges

    # Build line -> access_mode map from AST
    line_modes: Dict[int, str] = {}
    for node in walk_module(tree):
        if isinstance(node, ast.Assign):
            line_modes[node.lineno] = "write"
        elif isinstance(node, ast.AugAssign):
            line_modes[node.lineno] = "mutate"
        elif isinstance(node, ast.AnnAssign):
            line_modes[node.lineno] = "write"
        elif isinstance(node, ast.Delete):
            line_modes[node.lineno] = "delete"
        elif isinstance(node, ast.Return):
            line_modes[node.lineno] = "read"
        elif isinstance(node, (ast.For, ast.AsyncFor)):
            line_modes[node.lineno] = "write"  # iteration variable
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            line_modes[node.lineno] = "write"  # context variable
        elif isinstance(node, ast.Yield) or isinstance(node, ast.YieldFrom):
            line_modes[node.lineno] = "read"

    # Pre-compute library_patterns line→mode map (per-language fallback).
    library_modes_by_line: Dict[int, str] = {}
    if source and config is not None and config.library_patterns:
        for site in scan_library_patterns(source, config):
            existing = library_modes_by_line.get(site.line)
            if existing is None or _mode_priority(site.access_mode) > \
                    _mode_priority(existing):
                library_modes_by_line[site.line] = site.access_mode

    if not line_modes and not library_modes_by_line:
        return edges

    for edge in edges:
        # ADR-0038 ruling 2 (INV-tibob / WI-hapab): N/A edge types carry no
        # access_mode — skip instantiates + the structural types (see the
        # matching gate in ``annotate_dataflow``).
        if is_access_mode_not_applicable(edge.edge_type):
            continue
        if edge.meta is not None and "access_mode" in edge.meta:
            continue
        if edge.evidence_type in _READ_EVIDENCE_TYPES:
            # INV-kudug: a read-evidence edge (bare-name read, function
            # reference, module-attribute dereference) is a READ even when it
            # sits on an assignment / for / with line — it is the RHS value
            # being read, not the target being bound. Derive 'read' from the
            # evidence type; the line-statement heuristic below only knows the
            # statement kind (this generalises the calls-on-write-line
            # downgrade just below to all read-evidence edge types).
            mode = "read"
        else:
            mode = line_modes.get(edge.line)
            if mode is not None:
                # Call edges on assignment/augmented-assignment lines are
                # reads: the call produces a value consumed by the assignment
                # (RHS). Even in `foo().bar = x`, the call reads the object.
                if mode in ("write", "mutate") and edge.edge_type == "calls":
                    mode = "read"
            elif library_modes_by_line:
                # AST walk left this edge unclassified — try library_patterns.
                mode = library_modes_by_line.get(edge.line)
        if mode is not None:
            if edge.meta is None:
                edge.meta = {}
            edge.meta["access_mode"] = mode

    return edges


def _looks_like_regex(s: str) -> bool:
    """Heuristic: does this string look like it contains regex metacharacters?"""
    # If it has unescaped regex metacharacters, treat as regex
    return bool(re.search(r'(?<!\\)[\\()\[\]{}+*?|^$]', s))
