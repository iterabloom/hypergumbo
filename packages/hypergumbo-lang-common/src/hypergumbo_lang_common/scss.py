# SPDX-License-Identifier: AGPL-3.0-or-later
"""SCSS/Sass stylesheet analyzer using tree-sitter.

SCSS (Sassy CSS) is a CSS preprocessor that adds variables, mixins, nesting,
and other powerful features to CSS. Understanding SCSS structure helps with
styling architecture and design system analysis.

How It Works
------------
Uses TreeSitterAnalyzer base class for grammar checking and parser creation.
1. Uses tree-sitter-scss grammar from tree-sitter-language-pack
2. Extracts variables, mixins, functions, and rule sets
3. Links mixin includes (@include) to mixin definitions

``ScssAnalyzer.analyze()`` is overridden to read each file once (its
symbols and its ``@include`` sites; forked workers may share the reads out)
and then, in file order, to draw each file's includes against the mixins
that file defined before the include and those the files before it defined.
An ``@include`` is resolved against the mixins seen so far, so an include
processed before its mixin's definition (later in the same file, or in a
file walked later) gets the dangling target even though the mixin exists.
File processing order therefore affects which includes resolve.

Symbols Extracted
-----------------
- **Variables**: top-level SCSS variable declarations ($variable-name)
- **Mixins**: Mixin definitions (@mixin name)
- **Functions**: Function definitions (@function name)
- **Rule sets**: CSS selectors with their blocks

Edges Extracted
---------------
- **includes**: stylesheet file -> mixin for each @include, confidence 0.95
  either way. ``is_resolved`` is true when the mixin was already seen in any
  file processed so far, and false (to a dangling mixin id) otherwise.

Identity
--------
Every symbol mints ``make_doc_symbol_ids``. Mixins, functions and rule sets
hash the rules and directives enclosing them (``_scope``: a rule's selector
list, an at-rule's or control directive's prelude), so ``.item``
nested in ``.a`` and in ``.b``, or in the ``@if`` and the ``@else`` branch,
are two identities and deleting the first parent moves nothing (INV-punig;
ADR-0035 §1, scheme v9). Variables are top-level by construction. A
top-level symbol hashes no scope and keeps its value.

Shapes
------
A mixin's and a function's ``shape_id`` (spec §6, for ``repeat-finder``;
WI-gifak) is the skeleton of its whole ``mixin_statement`` /
``function_statement``: name, parameters and the block of rules and
directives it holds. tree-sitter-scss parses a ``@mixin`` or ``@function``
only with its block (one without is an ``ERROR`` node, and no symbol), so
every emitted one has a body to shape. Each is handed over as
``FileAnalysis.add_symbol``'s ``shape_from``, and ``analyze()``, which
replaces the base loop, runs the shared shape step (``stamp_shape_ids``) once
per file. Variables and rule sets carry no shape: ``repeat-finder`` does not
compare them.

Why This Design
---------------
- SCSS variables reveal design tokens and theming
- Mixins show reusable styling patterns
- Functions indicate computation in stylesheets
- Rule sets reveal component styling structure
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, NamedTuple, Optional

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import AnalysisRun, Edge, NodeId, PASS_VERSION, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    file_outcome,
    files_in_workers,
    skipping_failed_file,
    AnalysisResult,
    TreeSitterAnalyzer,
    ancestor_labels,
    block_prelude,
    make_doc_symbol_ids,
    make_file_id,
    populate_docstrings_from_tree,
    stamp_shape_ids,
    FileAnalysis,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.analyze.base import node_own_text as _get_node_text
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter


PASS_ID = make_pass_id("scss")


def find_scss_files(repo_root: Path) -> list[Path]:
    """Find all SCSS/Sass files in the repository, excluding vendor dirs."""
    return sorted(set(find_files(repo_root, ["*.scss", "*.sass"])))



def _categorize_variable(name: str) -> str:
    """Categorize a variable by its name."""
    name_lower = name.lower()
    if "color" in name_lower or "bg" in name_lower or "foreground" in name_lower:
        return "color"
    elif "font" in name_lower or "text" in name_lower or "typography" in name_lower:
        return "typography"
    elif "spacing" in name_lower or "margin" in name_lower or "padding" in name_lower:
        return "spacing"
    elif "border" in name_lower or "radius" in name_lower:
        return "border"
    elif "breakpoint" in name_lower or "screen" in name_lower or "media" in name_lower:
        return "breakpoint"
    elif "z-index" in name_lower or "layer" in name_lower:
        return "layer"
    elif "shadow" in name_lower:
        return "shadow"
    elif "transition" in name_lower or "animation" in name_lower or "duration" in name_lower:
        return "animation"
    return "general"


def _categorize_selector(selector: str) -> str:
    """Categorize a selector by its type."""
    selector = selector.strip()
    if selector.startswith("#"):
        return "id"
    elif selector.startswith("."):
        return "class"
    elif selector.startswith("&"):
        return "nesting"
    elif selector.startswith("@"):  # pragma: no cover
        return "at-rule"
    elif selector.startswith(":"):
        return "pseudo"
    elif selector.startswith("["):
        return "attribute"
    elif "," in selector:
        return "multiple"
    return "element"


def _scope(node: "tree_sitter.Node") -> list[str]:
    """The rules and directives enclosing ``node``, outermost first: each
    labelled by what precedes its ``{ ... }`` block (``block_prelude``), a
    rule set by its selector list, an at-rule or control directive by its
    prelude."""
    return ancestor_labels(node, block_prelude)


def _extract_params(node: "tree_sitter.Node") -> list[str]:
    """Extract parameter names from a parameters node."""
    params: list[str] = []
    for child in node.children:
        if child.type == "parameter":
            param_text = _get_node_text(child).strip()
            # Extract just the variable name
            if ":" in param_text:
                param_text = param_text.split(":")[0].strip()
            if param_text.startswith("$"):
                params.append(param_text)
    return params


def _extract_scss_symbols(
    node: "tree_sitter.Node",
    path: Path,
    repo_root: Path,
    declared: FileAnalysis,
    edges: list[_Include],
    execution_id: str,
    mixin_definitions: dict[str, str],
) -> None:
    """Extract symbols from a syntax tree node (recursive)."""
    # Check for top-level variable declarations
    if node.type == "declaration" and node.parent and node.parent.type == "stylesheet":
        _extract_variable(node, path, repo_root, declared)
    elif node.type == "mixin_statement":
        _extract_mixin(node, path, repo_root, declared, mixin_definitions)
    elif node.type == "function_statement":
        _extract_function(node, path, repo_root, declared)
    elif node.type == "rule_set":
        _extract_rule_set(node, path, repo_root, declared)
    elif node.type == "include_statement":
        _extract_include(node, path, repo_root, declared, edges, execution_id, mixin_definitions)

    for child in node.children:
        _extract_scss_symbols(child, path, repo_root, declared, edges, execution_id, mixin_definitions)


def _extract_variable(
    node: "tree_sitter.Node", path: Path, repo_root: Path,
    declared: FileAnalysis,
) -> None:
    """Extract a variable declaration."""
    var_name = ""
    var_value = ""

    for child in node.children:
        if child.type == "property_name" and _get_node_text(child).startswith("$"):
            var_name = _get_node_text(child)
        elif child.type not in (":", ";"):
            # Capture the value (could be color, number, string, etc.)
            if not var_value:
                var_value = _get_node_text(child).strip()

    if not var_name:
        return  # pragma: no cover

    rel_path = path.relative_to(repo_root)
    line = node.start_point[0] + 1

    span = Span(
        start_line=line,
        start_col=node.start_point[1],
        end_line=node.end_point[0] + 1,
        end_col=node.end_point[1],
    )

    # INV-dulah: node.id and canonical stable_id minted together from one
    # arg set (make_doc_symbol_ids) so they can never drift. node.id is
    # byte-identical to the historical raw composite for this analyzer.
    symbol_id, stable_id = make_doc_symbol_ids(
        "scss", rel_path, "variable", var_name,
        span.start_line, span.end_line,
    )

    # Categorize variable by name
    category = _categorize_variable(var_name)

    symbol = Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=var_name,
        kind="variable",
        language="scss",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=f"{var_name}: {var_value}",
        meta={
            "value": var_value,
            "category": category,
        },
    )
    declared.add_symbol(symbol)


def _extract_mixin(
    node: "tree_sitter.Node", path: Path, repo_root: Path,
    declared: FileAnalysis, mixin_definitions: dict[str, str],
) -> None:
    """Extract a mixin definition."""
    mixin_name = ""
    params: list[str] = []

    for child in node.children:
        if child.type == "identifier":
            mixin_name = _get_node_text(child)
        elif child.type == "parameters":
            params = _extract_params(child)

    if not mixin_name:
        return  # pragma: no cover

    rel_path = path.relative_to(repo_root)
    line = node.start_point[0] + 1

    span = Span(
        start_line=line,
        start_col=node.start_point[1],
        end_line=node.end_point[0] + 1,
        end_col=node.end_point[1],
    )

    # INV-dulah: node.id and canonical stable_id minted together from one
    # arg set (make_doc_symbol_ids) so they can never drift. node.id is
    # byte-identical to the historical raw composite for this analyzer.
    symbol_id, stable_id = make_doc_symbol_ids(
        "scss", rel_path, "mixin", mixin_name,
        span.start_line, span.end_line, _scope(node),
    )

    # Track mixin for edge creation

    param_str = ", ".join(params) if params else ""
    signature = f"@mixin {mixin_name}({param_str})" if params else f"@mixin {mixin_name}"

    symbol = Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=mixin_name,
        kind="mixin",
        language="scss",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=signature,
        meta={
            "params": params,
            "param_count": len(params),
        },
        cyclomatic_complexity=compute_cyclomatic_complexity(node, "scss"),
        line_span=node.end_point[0] - node.start_point[0] + 1,
    )
    declared.add_symbol(symbol, shape_from=node)
    # The id it holds after ``add_symbol`` (a same-line twin's carries its column).
    mixin_definitions[mixin_name] = symbol.id


def _extract_function(
    node: "tree_sitter.Node", path: Path, repo_root: Path,
    declared: FileAnalysis,
) -> None:
    """Extract a function definition."""
    func_name = ""
    params: list[str] = []

    for child in node.children:
        if child.type == "identifier":
            func_name = _get_node_text(child)
        elif child.type == "parameters":
            params = _extract_params(child)

    if not func_name:
        return  # pragma: no cover

    rel_path = path.relative_to(repo_root)
    line = node.start_point[0] + 1

    span = Span(
        start_line=line,
        start_col=node.start_point[1],
        end_line=node.end_point[0] + 1,
        end_col=node.end_point[1],
    )

    # INV-dulah: node.id and canonical stable_id minted together from one
    # arg set (make_doc_symbol_ids) so they can never drift. node.id is
    # byte-identical to the historical raw composite for this analyzer.
    symbol_id, stable_id = make_doc_symbol_ids(
        "scss", rel_path, "function", func_name,
        span.start_line, span.end_line, _scope(node),
    )

    param_str = ", ".join(params) if params else ""
    signature = f"@function {func_name}({param_str})"

    symbol = Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=func_name,
        kind="function",
        language="scss",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=signature,
        meta={
            "params": params,
            "param_count": len(params),
        },
        cyclomatic_complexity=compute_cyclomatic_complexity(node, "scss"),
        line_span=node.end_point[0] - node.start_point[0] + 1,
    )
    declared.add_symbol(symbol, shape_from=node)


def _extract_rule_set(
    node: "tree_sitter.Node", path: Path, repo_root: Path,
    declared: FileAnalysis,
) -> None:
    """Extract a rule set (selector + block)."""
    selector = ""

    for child in node.children:
        if child.type == "selectors":
            selector = _get_node_text(child).strip()
            break

    if not selector:
        return  # pragma: no cover

    rel_path = path.relative_to(repo_root)
    line = node.start_point[0] + 1

    span = Span(
        start_line=line,
        start_col=node.start_point[1],
        end_line=node.end_point[0] + 1,
        end_col=node.end_point[1],
    )

    # INV-dulah: node.id and canonical stable_id minted together from one
    # arg set (make_doc_symbol_ids) so they can never drift. node.id is
    # byte-identical to the historical raw composite for this analyzer.
    symbol_id, stable_id = make_doc_symbol_ids(
        "scss", rel_path, "rule_set", selector[:30],
        span.start_line, span.end_line, _scope(node),
    )

    # Categorize selector
    selector_type = _categorize_selector(selector)

    symbol = Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=selector,
        kind="rule_set",
        language="scss",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=selector,
        meta={
            "selector_type": selector_type,
        },
    )
    declared.add_symbol(symbol)


def _extract_include(
    node: "tree_sitter.Node", path: Path, repo_root: Path,
    declared: FileAnalysis, edges: list[_Include],
    execution_id: str, mixin_definitions: dict[str, str],
) -> None:
    """Record a mixin include, for :func:`_include_edge` to draw.

    The include is kept with the id of the mixin of its name that its own
    file defined before it, if any: a file may be read in a forked worker,
    which cannot see what the files before it defined. The run adds those
    (``ScssAnalyzer.analyze``) when it draws the edge."""
    mixin_name = ""

    for child in node.children:
        if child.type == "identifier":
            mixin_name = _get_node_text(child)
            break

    if not mixin_name:
        return  # pragma: no cover

    rel_path = path.relative_to(repo_root)
    line = node.start_point[0] + 1
    # By keyword: the id-construction check reads a field at the values
    # passed for it by name.
    edges.append(_Include(
        stylesheet_id=make_file_id("scss", str(rel_path)), mixin_name=mixin_name,
        line=line, own_definition=mixin_definitions.get(mixin_name),
    ))


class _Include(NamedTuple):
    """One ``@include`` of a file: the stylesheet's id, the mixin's name,
    the line, and the id of the mixin of that name the file itself defined
    before the include (``None`` if it defined none)."""

    stylesheet_id: NodeId
    mixin_name: str
    line: int
    own_definition: Optional[str]


def _include_edge(
    include: _Include, mixin_definitions: dict[str, str], execution_id: str,
) -> Edge:
    """The ``includes`` edge of ``include``, where ``mixin_definitions`` holds
    the mixins the files before its file defined."""
    # Cluster E sub-case (b) per audit-findings 0010: per-include Symbol
    # was redundant. Edge src is now the stylesheet file id; edge is
    # emitted unconditionally — when the mixin isn't defined in the
    # local file, dst is a 5-part dangling id so unresolved-include
    # cases keep their representation in the graph.
    mixin_name = include.mixin_name
    dst = include.own_definition or mixin_definitions.get(mixin_name)
    return Edge.create(
        src=include.stylesheet_id,
        dst=dst or f"scss:mixin:{mixin_name}:1-1:{mixin_name}:mixin",
        edge_type="includes",
        line=include.line,
        origin=PASS_ID,
        origin_run_id=execution_id,
        evidence_type="include",
        # ADR-0039: the include is certain, so it derives the base;
        # a target defined elsewhere is unresolved (ADR-0037).
        is_resolved=dst is not None,
        meta={"mixin_name": mixin_name, "ref_construct": "sass_mixin"},
    )


class _ScssFile(NamedTuple):
    """What reading one file gave: its symbols (``None`` if the reading
    raised before they were complete), its includes and the mixins it
    defined (as far as it got), and whether the whole reading succeeded."""

    symbols: Optional[list[Symbol]]
    includes: list[_Include]
    mixin_definitions: dict[str, str]
    analyzed: bool


class ScssAnalyzer(TreeSitterAnalyzer):
    """Analyzer for SCSS/Sass stylesheet files using TreeSitterAnalyzer base class."""

    lang = "scss"
    file_patterns: ClassVar[list[str]] = ["*.scss", "*.sass"]
    language_pack_name = "scss"
    #: ``analyze`` shares its files among forked workers.
    own_loop_in_workers: ClassVar[bool] = True

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """Override analyze for SCSS's single-pass mixin tracking."""
        import time as _time
        import warnings

        start_time = _time.time()
        run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

        if not self._check_grammar_available():
            warnings.warn(
                f"{self.lang} analysis skipped: grammar not available. "
                f"Install the required tree-sitter grammar package.",
                UserWarning,
                stacklevel=2,
            )
            run.duration_ms = int((_time.time() - start_time) * 1000)
            return AnalysisResult(
                run=run,
                skipped=True,
                skip_reason=f"{self.lang} tree-sitter grammar not available",
                skip_reason_code=DEPENDENCY_UNAVAILABLE,
            )

        files = find_scss_files(repo_root)
        if not files:
            return AnalysisResult(
                symbols=[],
                edges=[],
                run=None,
            )

        parser = self._create_parser()
        symbols: list[Symbol] = []
        edges: list[Edge] = []
        files_analyzed = 0
        mixin_definitions: dict[str, str] = {}  # mixin name -> symbol id

        def read(path: Path) -> _ScssFile:
            file_symbols: Optional[list[Symbol]] = None
            includes: list[_Include] = []
            defined: dict[str, str] = {}
            analyzed = False
            with skipping_failed_file(run, str(path.relative_to(repo_root)), "symbols"):
                content = path.read_bytes()
                tree = parser.parse(content)
                # Every symbol goes through ``add_symbol``: two same-name
                # declarations on one line are two symbols with one location id,
                # and the later takes its ``@<column>`` (ADR-0036 Ruling 1).
                declared = FileAnalysis()
                _extract_scss_symbols(
                    tree.root_node, path, repo_root,
                    declared, includes, run.execution_id, defined,
                )
                # This analyze() replaces the base loop: run its shape step here.
                stamp_shape_ids(declared)
                file_symbols = declared.symbols
                populate_docstrings_from_tree(tree.root_node, content, declared.symbols)
                analyzed = True
            return _ScssFile(file_symbols, includes, defined, analyzed)

        # A file's reading sees only the file: forked workers may share the
        # files out (``files_in_workers``). Its includes are drawn here, in
        # file order, against the mixins the files before it defined, as a
        # serial loop draws them.
        outcomes = files_in_workers(files, read, run)
        for index, path in enumerate(files):
            found = file_outcome(outcomes, index, path, read, run)
            edges.extend(
                _include_edge(include, mixin_definitions, run.execution_id)
                for include in found.includes
            )
            mixin_definitions.update(found.mixin_definitions)
            if found.symbols is not None:
                symbols.extend(found.symbols)
            files_analyzed += found.analyzed

        run.duration_ms = int((_time.time() - start_time) * 1000)
        run.files_analyzed = files_analyzed

        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            run=run,
        )


_analyzer = ScssAnalyzer()


def is_scss_tree_sitter_available() -> bool:
    """Check if tree-sitter-scss is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("scss", language_state="no_taxonomy_spec")  # WI-futin
def analyze_scss(repo_root: Path) -> AnalysisResult:
    """Analyze SCSS/Sass stylesheet files in a repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult containing extracted symbols and edges
    """
    return _analyzer.analyze(repo_root)
