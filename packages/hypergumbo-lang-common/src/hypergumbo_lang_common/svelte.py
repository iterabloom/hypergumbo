# SPDX-License-Identifier: AGPL-3.0-or-later
"""Svelte component analyzer using tree-sitter.

Svelte is a modern web framework that compiles components to efficient
vanilla JavaScript. .svelte files contain HTML, JavaScript (<script>),
and CSS (<style>) in a single-file component format.

How It Works
------------
Uses TreeSitterAnalyzer base class for grammar checking and parser creation.
1. Uses tree-sitter-svelte grammar from tree-sitter-language-pack
2. Parses ``<script>`` import statements and walks the template (``<style>`` is not read)
3. Identifies component references and event handlers
4. Tracks control flow blocks (#if, #each, #await)

Symbols Extracted
-----------------
- **Slots**: Named and default slot definitions
- **Blocks**: Control flow blocks (if, each, await), named by block type and
  the first 20 characters of the expression (``if:count > 0``); the
  ``{#if ...}`` form is the signature
- **Events**: Event handlers on elements, named by element and event
  (``button:click``); ``on:click`` is the signature

Edges Extracted
---------------
- **imports**: One edge per capitalized (component) tag, from the file to
  the imported component. A relative import (``./Child.svelte``) of a file
  in the tree ends on that file's node (``file_reference_dst``); an aliased
  or missing one keeps the module-import placeholder
  ``svelte:<path>:0-0:module:module``; a tag with no matching import is an
  unresolved edge to ``svelte:component:<Tag>:0-0:<Tag>:component``
  (ADR-0023 §6 folded the former `imports_component` type into
  canonical `imports`)

Identity
--------
Every symbol mints ``make_doc_symbol_ids`` from its own name, so the
id's name slot is the sanitized name (ADR-0036 Ruling 1), and with the chain
of elements and control-flow blocks around it (``div/if:x``; the element by its tag name, the
block by its type and expression as its own name is, but with the expression
in canonical spacing, ``layout_free``, since scheme v19; the block's own name
keeps the expression as written), so ``{#if x}`` in a ``<div>`` and
the same block in a ``<section>`` are two identities and deleting the first
moves nothing (they tied, and the per-file split pass numbered them, before
INV-punig; ADR-0035 §1, scheme v9). Two identical blocks in one chain are a
same-scope tie.

Why This Design
---------------
- Svelte uses single-file components with three sections
- Understanding component hierarchy reveals app structure
- Slot definitions show component composition patterns
- Control flow blocks indicate dynamic rendering logic
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Optional

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    file_outcome,
    files_in_workers,
    skipping_failed_file,
    AnalysisResult,
    ancestor_labels,
    html_element_tag,
    layout_free,
    make_doc_symbol_ids,
    make_file_id,
    make_module_import_dst,
    populate_docstrings_from_tree,
    TreeSitterAnalyzer,
)
from hypergumbo_core.analyze.file_records import file_reference_dst
from hypergumbo_core.analyze.registry import MergeDisjoint, register_analyzer
from hypergumbo_core.analyze.base import node_own_text as _get_node_text
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter


PASS_ID = make_pass_id("svelte")


def find_svelte_files(repo_root: Path) -> list[Path]:
    """Find all Svelte component files in the repository."""
    return sorted(find_files(repo_root, ["*.svelte"]))



# Built-in HTML elements should not be treated as components
HTML_ELEMENTS = {
    "a", "abbr", "address", "area", "article", "aside", "audio", "b", "base",
    "bdi", "bdo", "blockquote", "body", "br", "button", "canvas", "caption",
    "cite", "code", "col", "colgroup", "data", "datalist", "dd", "del",
    "details", "dfn", "dialog", "div", "dl", "dt", "em", "embed", "fieldset",
    "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5",
    "h6", "head", "header", "hgroup", "hr", "html", "i", "iframe", "img",
    "input", "ins", "kbd", "label", "legend", "li", "link", "main", "map",
    "mark", "menu", "meta", "meter", "nav", "noscript", "object", "ol",
    "optgroup", "option", "output", "p", "picture", "pre", "progress", "q",
    "rp", "rt", "ruby", "s", "samp", "script", "section", "select", "slot",
    "small", "source", "span", "strong", "style", "sub", "summary", "sup",
    "table", "tbody", "td", "template", "textarea", "tfoot", "th", "thead",
    "time", "title", "tr", "track", "u", "ul", "var", "video", "wbr",
    # SVG elements
    "svg", "path", "circle", "rect", "line", "polyline", "polygon", "text",
    "g", "defs", "use", "symbol", "clipPath", "mask", "pattern", "image",
    "linearGradient", "radialGradient", "stop", "filter", "feBlend",
    "feColorMatrix", "feGaussianBlur",
}

# Svelte special elements
SVELTE_SPECIAL_ELEMENTS = {
    "svelte:self", "svelte:component", "svelte:window", "svelte:document",
    "svelte:body", "svelte:head", "svelte:options", "svelte:fragment",
    "svelte:element",
}


def _extract_script_imports(
    node: "tree_sitter.Node",
    current_imports: dict[str, str],
) -> None:
    """Extract component imports from script element."""
    for child in node.children:
        if child.type == "raw_text":
            script_content = _get_node_text(child)
            _parse_imports(script_content, current_imports)
            break


def _parse_imports(script: str, current_imports: dict[str, str]) -> None:
    """Parse import statements from script content."""
    # Match: import Component from './Component.svelte';
    # Match: import { A, B } from './components';
    import_pattern = re.compile(
        r"import\s+(?:(\w+)|{\s*([^}]+)\s*})\s+from\s+['\"]([^'\"]+)['\"]",
        re.MULTILINE,
    )

    for _line_offset, line in enumerate(script.split("\n")):
        for match in import_pattern.finditer(line):
            default_import = match.group(1)
            named_imports = match.group(2)
            import_path = match.group(3)

            # Track Svelte component imports
            if import_path.endswith(".svelte"):
                if default_import:
                    current_imports[default_import] = import_path
                if named_imports:
                    for name in named_imports.split(","):
                        name = name.strip()
                        if name and name[0].isupper():
                            current_imports[name] = import_path


#: Control-flow block node types and the name each block takes.
_BLOCK_TYPES = {"if_statement": "if", "each_statement": "each", "await_statement": "await"}


def _block_expression(node: "tree_sitter.Node") -> str:
    """The expression a control-flow block opens with (``x`` in ``{#if x}``)."""
    expression = ""
    for child in node.children:
        if child.type in ("if_start_expr", "each_start_expr", "await_start_expr"):
            for expr_child in child.children:
                if expr_child.type in ("raw_text_expr", "raw_text_each"):
                    expression = _get_node_text(expr_child).strip()
                    break
            break
    return expression


def _scope_label(node: "tree_sitter.Node") -> Optional[str]:
    """The scope an ancestor opens (see the module docstring): an element its
    tag name, a control-flow block its type and the first 20 characters of
    its expression in canonical spacing (``if:count > 0``; WI-radim).

    The expression is code, so its layout is not an id input of what the
    block holds: ``{#if count  >\n 0}`` labels as ``{#if count > 0}`` does.
    (The block's own name keeps its expression as written: whether a doc
    symbol's name is hashed layout-free is open.)"""
    block_type = _BLOCK_TYPES.get(node.type)
    if block_type is not None:
        return f"{block_type}:{layout_free(_block_expression(node))[:20]}"
    return html_element_tag(node)


def _enclosing_scopes(node: Optional["tree_sitter.Node"]) -> list[str]:
    """The elements and blocks around ``node``, outermost first."""
    return ancestor_labels(node, _scope_label) if node is not None else []


def _extract_svelte_symbols(
    node: "tree_sitter.Node",
    path: Path,
    repo_root: Path,
    content: bytes,
    symbols: list[Symbol],
    edges: list[Edge],
    execution_id: str,
    current_imports: dict[str, str],
) -> None:
    """Extract symbols from a syntax tree node (recursive)."""
    if node.type == "script_element":
        _extract_script_imports(node, current_imports)
    elif node.type == "element":
        _extract_element(node, path, repo_root, symbols, edges, execution_id, current_imports)
        # Recurse into element children but skip start_tag/self_closing_tag
        for child in node.children:
            if child.type not in ("start_tag", "self_closing_tag"):
                _extract_svelte_symbols(child, path, repo_root, content, symbols, edges, execution_id, current_imports)
        return  # Already handled children above
    elif node.type in _BLOCK_TYPES:
        _extract_control_block(node, path, repo_root, symbols, _BLOCK_TYPES[node.type])

    for child in node.children:
        _extract_svelte_symbols(child, path, repo_root, content, symbols, edges, execution_id, current_imports)


def _extract_element(
    node: "tree_sitter.Node",
    path: Path,
    repo_root: Path,
    symbols: list[Symbol],
    edges: list[Edge],
    execution_id: str,
    current_imports: dict[str, str],
) -> None:
    """Extract information from an HTML element."""
    for child in node.children:
        if child.type == "start_tag":
            _process_tag(child, path, repo_root, symbols, edges, execution_id, current_imports)
            break
        elif child.type == "self_closing_tag":
            _process_tag(child, path, repo_root, symbols, edges, execution_id, current_imports)
            break


def _process_tag(
    node: "tree_sitter.Node",
    path: Path,
    repo_root: Path,
    symbols: list[Symbol],
    edges: list[Edge],
    execution_id: str,
    current_imports: dict[str, str],
) -> None:
    """Process a tag node (start_tag or self_closing_tag)."""
    tag_name = ""
    events: list[str] = []
    has_slot_attr = False

    for child in node.children:
        if child.type == "tag_name":
            tag_name = _get_node_text(child)
        elif child.type == "attribute":
            attr_name = ""
            for attr_child in child.children:
                if attr_child.type == "attribute_name":
                    attr_name = _get_node_text(attr_child)
                    break

            # Check for event handlers
            if attr_name.startswith("on:"):
                event_name = attr_name[3:]
                events.append(event_name)

            # Check for slot attribute
            if attr_name == "slot":
                has_slot_attr = True

    if not tag_name:
        return  # pragma: no cover

    rel_path = path.relative_to(repo_root)
    line = node.start_point[0] + 1

    # Check if this is a component reference (capitalized = always a component in Svelte)
    if tag_name[0].isupper():
        import_path = current_imports.get(tag_name, "")

        # Cluster F per audit-findings 0011: per-reference component_ref
        # Symbol was redundant (dst-kind leakage of imports Edge). Edge
        # src is now the source-file id; the component name and source
        # path move to Edge.meta. The Edge is emitted unconditionally —
        # when import_path is empty (unresolved local reference), dst is
        # a 5-part dangling component id so the relationship keeps
        # representation in the graph.
        if import_path:
            # A relative import of a file in the tree ends on that file's
            # node. Anything else (an alias, a missing file) keeps the
            # canonical module-import id (WI-bufar-pokam), never the bare
            # path, which finalize would render with ``<unknown>``.
            edge_dst = file_reference_dst(
                "svelte", path, rel_path.as_posix(), import_path,
            ) or make_module_import_dst("svelte", import_path)
        else:
            edge_dst = f"svelte:component:{tag_name}:0-0:{tag_name}:component"
        edge = Edge.create(
            src=make_file_id("svelte", str(rel_path)),
            dst=edge_dst,
            edge_type="imports",
            line=line,
            origin=PASS_ID,
            origin_run_id=execution_id,
            evidence_type="import",
            # ADR-0039: the component reference is certain, so it
            # derives the import base; an unimported tag names no import
            # and is unresolved (ADR-0037). It was 0.95 / 0.6.
            is_resolved=bool(import_path),
            meta={
                "import_path": import_path,
                "source_path": str(rel_path),
                "component_name": tag_name,
                "events": events,
                "has_slot_attr": has_slot_attr,
            },
        )
        edges.append(edge)

    # Check for slot elements
    elif tag_name == "slot":
        slot_name = "default"
        # Look for name attribute
        for child in node.children:
            if child.type == "attribute":
                attr_name = ""
                attr_value = ""
                for attr_child in child.children:
                    if attr_child.type == "attribute_name":
                        attr_name = _get_node_text(attr_child)
                    elif attr_child.type == "quoted_attribute_value":
                        attr_value = _get_node_text(attr_child).strip("\"'")
                if attr_name == "name" and attr_value:
                    slot_name = attr_value

        span = Span(
            start_line=line,
            start_col=node.start_point[1],
            end_line=node.end_point[0] + 1,
            end_col=node.end_point[1],
        )
        # node.id and stable_id are now minted together from one arg set by
        # make_doc_symbol_ids so they can never drift (INV-dulah). node.id is
        # byte-identical to the old composite (zero-change migration).
        symbol_id, stable_id = make_doc_symbol_ids(
            "svelte", str(rel_path), "slot", slot_name,
            span.start_line, span.end_line, scope=_enclosing_scopes(node.parent),
        )

        symbol = Symbol(
            id=symbol_id,
            stable_id=stable_id,
            name=slot_name,
            kind="slot",
            language="svelte",
            path=str(rel_path),
            span=span,
            origin=PASS_ID,
            signature=f"<slot name=\"{slot_name}\">" if slot_name != "default" else "<slot>",
            meta={"is_default": slot_name == "default"},
        )
        symbols.append(symbol)

    # Record event handlers: one symbol per event of the element. Two
    # handlers of one event on one element (``on:click={a} on:click={b}``,
    # valid Svelte) are one subscription; the symbol records no handler, so
    # a second one carried the same facts under the same id (WI-supar).
    if events:
        for event in dict.fromkeys(events):
            span = Span(
                start_line=line,
                start_col=node.start_point[1],
                end_line=node.end_point[0] + 1,
                end_col=node.end_point[1],
            )
            # node.id and stable_id are now minted together from one arg set by
            # make_doc_symbol_ids so they can never drift (INV-dulah). node.id is
            # byte-identical to the old composite (zero-change migration).
            # The name is the string both ids are minted from, the element
            # and the event (``button:click``), so the id's name slot is the
            # sanitized name (ADR-0036 Ruling 1; WI-funip).
            event_symbol_name = f"{tag_name}:{event}"
            symbol_id, stable_id = make_doc_symbol_ids(
                "svelte", str(rel_path), "event", event_symbol_name,
                span.start_line, span.end_line, scope=_enclosing_scopes(node.parent),
            )

            symbol = Symbol(
                id=symbol_id,
                stable_id=stable_id,
                name=event_symbol_name,
                kind="event",
                language="svelte",
                path=str(rel_path),
                span=span,
                origin=PASS_ID,
                signature=f"on:{event}",
                meta={"element": tag_name},
            )
            symbols.append(symbol)


def _extract_control_block(
    node: "tree_sitter.Node",
    path: Path,
    repo_root: Path,
    symbols: list[Symbol],
    block_type: str,
) -> None:
    """Extract a Svelte control flow block."""
    rel_path = path.relative_to(repo_root)
    line = node.start_point[0] + 1

    expression = _block_expression(node)

    span = Span(
        start_line=line,
        start_col=node.start_point[1],
        end_line=node.end_point[0] + 1,
        end_col=node.end_point[1],
    )
    # node.id and stable_id are now minted together from one arg set by
    # make_doc_symbol_ids so they can never drift (INV-dulah). node.id is
    # byte-identical to the old composite (zero-change migration).
    # The name is the string both ids are minted from: the block type and
    # the first 20 characters of its expression (``if:count > 0``), so the
    # id's name slot is the sanitized name (ADR-0036 Ruling 1; WI-funip). The
    # ``{#if ...}`` form is the signature.
    block_symbol_name = f"{block_type}:{expression[:20]}"
    symbol_id, stable_id = make_doc_symbol_ids(
        "svelte", str(rel_path), "block", block_symbol_name,
        span.start_line, span.end_line, scope=_enclosing_scopes(node),
    )

    # Count nested elements
    nested_count = 0
    for child in node.children:
        if child.type == "element":
            nested_count += 1

    symbol = Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=block_symbol_name,
        kind="block",
        language="svelte",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=f"{{#{block_type} {expression[:30]}}}",
        meta={
            "block_type": block_type,
            "expression": expression,
            "nested_elements": nested_count,
        },
    )
    symbols.append(symbol)


class SvelteAnalyzer(TreeSitterAnalyzer):
    """Analyzer for Svelte component files using TreeSitterAnalyzer base class."""

    lang = "svelte"
    file_patterns: ClassVar[list[str]] = ["*.svelte"]
    language_pack_name = "svelte"
    #: ``analyze`` shares its files among forked workers.
    own_loop_in_workers: ClassVar[bool] = True

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """Override analyze for Svelte's single-file component parsing."""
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

        files = find_svelte_files(repo_root)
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

        def read(path: Path) -> Optional[tuple[list[Symbol], list[Edge], bool]]:
            """The file's symbols and edges and whether its reading raised
            (then both are empty); ``None`` if it could not be read."""
            try:
                content = path.read_bytes()
            except OSError:  # pragma: no cover
                return None
            # A file whose reading raises is recorded, and what it added is
            # dropped.
            file_symbols: list[Symbol] = []
            file_edges: list[Edge] = []
            with skipping_failed_file(run, str(path.relative_to(repo_root)), "symbols") as failure:
                tree = parser.parse(content)
                current_imports: dict[str, str] = {}
                _extract_svelte_symbols(
                    tree.root_node, path, repo_root, content,
                    file_symbols, file_edges, run.execution_id, current_imports,
                )
                populate_docstrings_from_tree(tree.root_node, content, file_symbols)
            if failure.failed:
                return [], [], True
            return file_symbols, file_edges, False

        # A file's reading sees only the file: forked workers may share the
        # files out (``files_in_workers``); the results are added in file order.
        outcomes = files_in_workers(files, read, run)
        for index, path in enumerate(files):
            found = file_outcome(outcomes, index, path, read, run)
            if found is None:  # pragma: no cover - the file could not be read
                continue
            file_symbols, file_edges, failed = found
            if failed:
                run.files_skipped += 1
            else:
                symbols.extend(file_symbols)
                edges.extend(file_edges)
                files_analyzed += 1

        run.duration_ms = int((_time.time() - start_time) * 1000)
        run.files_analyzed = files_analyzed

        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            run=run,
        )


_analyzer = SvelteAnalyzer()


def is_svelte_tree_sitter_available() -> bool:
    """Check if tree-sitter-svelte is available."""
    return _analyzer._check_grammar_available()


# ADR-0057 §10 (WI-hohuh): the ``javascript`` analyzer also claims ``svelte``
# (it parses the <script> block); this one reads the template. Disjoint by
# construction and declared so — see js_ts.py's registration.
@register_analyzer("svelte", merge=MergeDisjoint(partners=("javascript",)))
def analyze_svelte(repo_root: Path) -> AnalysisResult:
    """Analyze Svelte component files in a repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult containing extracted symbols and edges
    """
    return _analyzer.analyze(repo_root)
