# SPDX-License-Identifier: AGPL-3.0-or-later
"""CSS stylesheet analysis using tree-sitter-css.

This module parses CSS files to extract structure information useful for
understanding project styling and theming.

How It Works
------------
Uses tree-sitter-css to parse CSS files and extract:
- @import statements (for cross-file dependencies)
- CSS variables (custom properties like --primary-color)
- @keyframes animations
- @media queries (breakpoints)
- @font-face declarations
- class and id selectors

The analyzer produces Symbols for:
- variable: CSS custom properties (--var-name)
- keyframes: @keyframes animations
- media: @media query breakpoints
- font_face: @font-face declarations
- class_selector: ``.class-name`` selectors
- id_selector: ``#id-name`` selectors

``@import`` rules are emitted as ``imports`` Edges only (no per-import
Symbol, per audit-findings 0010 Cluster E sub-case (b) fold).

``CSSAnalyzer`` overrides the base class's two-pass ``analyze`` with a single
pass: each ``*.css`` file is parsed once and ``_process_css_tree`` emits its
symbols and ``@import`` edges together, since no edge needs a cross-file
symbol lookup. Import edges originate from a per-file ``file``-kind id that
is not itself emitted as a Symbol.

Why This Design
---------------
- CSS analysis helps understand theming and styling patterns
- @import edges record cross-file dependencies: an import of a file the
  repository holds (resolved against the importing file's directory) lands
  on that file's file node; a URL, a protocol-relative URL, a path outside
  the repository or a missing file keeps the module placeholder
  ``css:<path>:0-0:module:module`` (WI-popak-mopad)
- Variable detection helps identify design system patterns
- Useful for frontend-heavy applications
- Identity (ADR-0035, WI-tusad): keyframes, media, font-face and selector
  symbols mint ``overload_arity.scoped_stable_id`` with the enclosing rules
  as the scope chain: each at-rule (``@media print``, ``@supports (...)``)
  and the selector list of the rule a selector sits in (``.btn:hover,
  #main``; :func:`_css_scope_label`). ``.btn`` in a rule under ``@media
  print`` and again under ``@media (max-width: 600px)`` is two symbols,
  which the floor key ``(kind, path, name)`` alone would tie and null. The same selector twice in one
  rule list (``.btn, .btn .icon``) remains a same-scope tie. Variables keep
  the backstop's ``variable`` table formula.
"""

import hashlib
import posixpath
from pathlib import Path
from typing import TYPE_CHECKING, Callable, ClassVar, Iterator, Optional

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import (
    AnalysisRun, Edge, NodeId, PASS_VERSION, Span, StableId, Symbol, make_pass_id,
)
from hypergumbo_core.analyze.base import (
    AnalysisResult, TreeSitterAnalyzer, ancestor_labels, file_outcome, files_in_workers,
    iter_tree, make_file_id, make_symbol_id, skipping_failed_file,
)
from hypergumbo_core.analyze.edge_target import in_tree_file_id
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import scoped_stable_id
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:  # pragma: no cover - typing only
    import tree_sitter


def _make_symbol_id(path: str, line: int, name: str, kind: str) -> NodeId:
    """Generate a unique symbol ID.

    Location-based, in ADR-0036's five-slot grammar, so a reader or a linker
    can recover the language, path, span, name and kind from the id; the
    location already makes it unique, so a digest would only hide them. The
    name slot is sanitized because a css selector may contain a colon
    (``a:hover``) and a colon there shifts every anchor (WI-vodin).
    """
    return make_symbol_id("css", path, line, line, name, kind)


def _local_import_resolver(
    repo_root: Path, css_file: Path,
) -> Callable[[str], Optional[str]]:
    """``@import`` path -> the file node id of the repository file it names.

    Resolved against the importing file's directory, as a browser does for a
    relative URL, and looked up with ``edge_target.in_tree_file_id``: ``None``
    for a URL with a scheme, a protocol-relative URL, a path outside the
    repository, a file that is not there, and a file discovery leaves out of
    the run (git ignores it, or a default exclude covers it). The last used
    to get a ``css:`` file node for a file no analyzer read. The id's
    language is the taxonomy's (``css`` for ``.css``, ``.scss``, ``.less``).
    """
    rel_importer = css_file.relative_to(repo_root).as_posix()
    here = posixpath.dirname(rel_importer)

    def resolve(import_path: str) -> Optional[str]:
        if "://" in import_path or import_path.startswith("//"):
            return None
        return in_tree_file_id(
            css_file, rel_importer, [posixpath.join(here, import_path)],
        )
    return resolve


def _make_edge_id(src: str, dst: str, edge_type: str) -> str:
    """Generate a unique edge ID."""
    key = f"{edge_type}:{src}:{dst}"
    return f"edge:sha256:{hashlib.sha256(key.encode()).hexdigest()[:16]}"


PASS_ID = make_pass_id("css")



def find_css_files(root: Path) -> Iterator[Path]:
    """Find all CSS files in a directory tree, excluding vendor dirs."""
    yield from find_files(root, ["*.css"])


def _get_node_text(node: "tree_sitter.Node", source: bytes) -> str:
    """Extract text from a tree-sitter node."""
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _extract_import_path(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract the path from an @import statement."""
    for child in node.children:
        if child.type == "string_value":
            text = _get_node_text(child, source)
            return text.strip("'\"")
        elif child.type == "call_expression":
            # url() function
            for sub in child.children:
                if sub.type == "arguments":
                    for arg in sub.children:
                        if arg.type == "string_value":
                            text = _get_node_text(arg, source)
                            return text.strip("'\"")
    return None  # pragma: no cover - defensive


def _extract_variable_name(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract the variable name from a declaration."""
    for child in node.children:
        if child.type == "property_name":
            name = _get_node_text(child, source)
            if name.startswith("--"):
                return name
    return None


def _extract_keyframes_name(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract the name from a @keyframes rule."""
    for child in node.children:
        if child.type == "keyframes_name":
            return _get_node_text(child, source)
    return None  # pragma: no cover - defensive


def _extract_media_query(node: "tree_sitter.Node", source: bytes) -> str:
    """Extract the media query string."""
    # Get the query part between @media and {
    text = _get_node_text(node, source)
    # Extract just the query part
    if text.startswith("@media"):
        brace_idx = text.find("{")
        if brace_idx > 0:
            query = text[6:brace_idx].strip()
            # Truncate long queries
            if len(query) > 50:
                return query[:47] + "..."  # pragma: no cover - edge case
            return query
    return "unknown"  # pragma: no cover - defensive


def _extract_font_family(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract the font-family from a @font-face rule."""
    for child in node.children:
        if child.type == "block":
            for decl in child.children:
                if decl.type == "declaration":
                    prop_name = None
                    for part in decl.children:
                        if part.type == "property_name":
                            prop_name = _get_node_text(part, source)
                        elif prop_name == "font-family":
                            # Get the value
                            for val in decl.children:
                                if val.type in ("string_value", "plain_value"):
                                    return _get_node_text(val, source).strip("'\"")
    return None  # pragma: no cover - defensive


def _css_scope_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The scope an ancestor opens, for a stable_id scope chain (see docstring).

    An at-rule (``media_statement``, ``supports_statement``,
    ``keyframes_statement``, ``at_rule``) is labelled by its prelude, the text
    before ``{``; a ``rule_set`` by its selector list. Whitespace collapsed.
    """
    if node.type == "rule_set":
        for child in node.children:
            if child.type == "selectors":
                return " ".join(_get_node_text(child, source).split())
        return None  # pragma: no cover - a rule_set always has selectors
    if node.type in ("media_statement", "supports_statement", "keyframes_statement", "at_rule"):
        return " ".join(_get_node_text(node, source).split("{", 1)[0].split())
    return None


def _css_stable_id(
    node: "tree_sitter.Node", source: bytes, rel_path: str, kind: str, name: str,
) -> StableId:
    """The ADR-0035 stable_id of a CSS symbol (see the module docstring)."""
    return scoped_stable_id(
        kind=kind, lang="css", path=rel_path, name=name,
        scope=ancestor_labels(node, lambda n: _css_scope_label(n, source)),
    )


def _process_css_tree(
    root_node: "tree_sitter.Node",
    symbols: list[Symbol],
    edges: list[Edge],
    rel_path: str,
    source: bytes,
    file_symbol_id: NodeId,
    *,
    run_id: str,
    local_import_id: Callable[[str], Optional[str]] | None = None,
) -> None:
    """Process a CSS AST tree and extract symbols using iterative traversal.

    ``local_import_id`` maps an ``@import`` path to the file node id of the
    repository file it names, or ``None`` (WI-popak-mopad).
    """
    for node in iter_tree(root_node):
        if node.type == "import_statement":
            import_path = _extract_import_path(node, source)
            if import_path:
                start_line = node.start_point[0] + 1
                # Only the imports Edge is emitted; a per-import Symbol would
                # duplicate it (audit-findings 0010). src is the file node id.
                # An import of a file this repository holds lands on that
                # file's node (WI-popak-mopad); a URL or a missing file gets
                # a module placeholder shaped like the js/ts import edge's
                # dst (module name in the path slot, the ``module`` name/kind
                # pair). The bare ``@import`` path is not an id, and
                # finalize's 4-part fallback would put it in the LANG slot
                # (INV-dulah).
                dst = (local_import_id(import_path) if local_import_id else None) or (
                    f"css:{import_path}:0-0:module:module"
                )
                edges.append(
                    Edge.create(
                        src=file_symbol_id,
                        dst=dst,
                        edge_type="imports",
                        evidence_type="ast_import",
                        line=start_line,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                    )
                )

        elif node.type == "declaration":
            var_name = _extract_variable_name(node, source)
            if var_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = _make_symbol_id(rel_path, start_line, var_name, "variable")

                symbols.append(
                    Symbol(
                        id=symbol_id,
                        stable_id=None,
                        shape_id=None,
                        # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                        kind="variable",
                        name=var_name,
                        path=rel_path,
                        language="css",
                        span=Span(
                            start_line=start_line,
                            start_col=node.start_point[1],
                            end_line=end_line,
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                )

        elif node.type == "keyframes_statement":
            name = _extract_keyframes_name(node, source)
            if name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = _make_symbol_id(rel_path, start_line, name, "keyframes")

                symbols.append(
                    Symbol(
                        id=symbol_id,
                        stable_id=_css_stable_id(node, source, rel_path, "keyframes", name),
                        shape_id=None,
                        # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                        kind="keyframes",
                        name=name,
                        path=rel_path,
                        language="css",
                        span=Span(
                            start_line=start_line,
                            start_col=node.start_point[1],
                            end_line=end_line,
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                )

        elif node.type == "media_statement":
            query = _extract_media_query(node, source)
            start_line = node.start_point[0] + 1
            end_line = node.end_point[0] + 1
            symbol_id = _make_symbol_id(rel_path, start_line, query, "media")

            symbols.append(
                Symbol(
                    id=symbol_id,
                    stable_id=_css_stable_id(node, source, rel_path, "media", query),
                    shape_id=None,
                    # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                    kind="media",
                    name=query,
                    path=rel_path,
                    language="css",
                    span=Span(
                        start_line=start_line,
                        start_col=node.start_point[1],
                        end_line=end_line,
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
            )
            # iter_tree will automatically recurse into media block children

        elif node.type == "at_rule":
            # Check what kind of at-rule this is by looking at the at_keyword
            at_keyword = None
            for child in node.children:
                if child.type == "at_keyword":
                    at_keyword = _get_node_text(child, source)
                    break

            if at_keyword == "@font-face":
                font_family = _extract_font_family(node, source)
                name = font_family or "unnamed"
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = _make_symbol_id(rel_path, start_line, name, "font_face")

                symbols.append(
                    Symbol(
                        id=symbol_id,
                        stable_id=_css_stable_id(node, source, rel_path, "font_face", name),
                        shape_id=None,
                        # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                        kind="font_face",
                        name=name,
                        path=rel_path,
                        language="css",
                        span=Span(
                            start_line=start_line,
                            start_col=node.start_point[1],
                            end_line=end_line,
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                )
            # Other at-rules (e.g. @charset, @namespace) - iter_tree will recurse

        elif node.type == "class_selector":
            # Extract class name (includes the dot)
            class_name = _get_node_text(node, source)
            if class_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = _make_symbol_id(rel_path, start_line, class_name, "class_selector")

                symbols.append(
                    Symbol(
                        id=symbol_id,
                        stable_id=_css_stable_id(node, source, rel_path, "class_selector", class_name),
                        shape_id=None,
                        # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                        kind="class_selector",
                        name=class_name,
                        path=rel_path,
                        language="css",
                        span=Span(
                            start_line=start_line,
                            start_col=node.start_point[1],
                            end_line=end_line,
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                )

        elif node.type == "id_selector":
            # Extract ID name (includes the hash)
            id_name = _get_node_text(node, source)
            if id_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = _make_symbol_id(rel_path, start_line, id_name, "id_selector")

                symbols.append(
                    Symbol(
                        id=symbol_id,
                        stable_id=_css_stable_id(node, source, rel_path, "id_selector", id_name),
                        shape_id=None,
                        # No canonical_name (name= carries it); the central post-pass stamps the fingerprint (ADR-0032).
                        kind="id_selector",
                        name=id_name,
                        path=rel_path,
                        language="css",
                        span=Span(
                            start_line=start_line,
                            start_col=node.start_point[1],
                            end_line=end_line,
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                )
        # iter_tree automatically handles recursion for all node types


class CSSAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based CSS analyzer.

    Uses tree-sitter-css to parse CSS files and extract imports, variables,
    keyframes, media queries, font-face declarations, class selectors, and
    ID selectors. Also creates import edges for @import statements.

    Overrides ``analyze`` because CSS uses a single-pass approach: both
    symbols and edges (@import) are extracted together in ``_process_css_tree``.
    """

    lang = "css"
    file_patterns: ClassVar[list[str]] = ["*.css"]
    #: ``analyze`` shares its files among forked workers.
    own_loop_in_workers: ClassVar[bool] = True
    grammar_module = "tree_sitter_css"

    def analyze(
        self,
        repo_root: Path,
        max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Run CSS analysis with single-pass symbol+edge extraction."""
        import time as _time
        import warnings as _warnings

        start_time = _time.time()
        run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

        if not self._check_grammar_available():
            _warnings.warn(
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

        parser = self._create_parser()

        symbols: list[Symbol] = []
        edges: list[Edge] = []
        files_analyzed = 0
        files_skipped = 0
        warnings_list: list[str] = []

        # Handle single file or directory
        if repo_root.is_file():  # pragma: no cover - single file mode
            css_files = [repo_root] if repo_root.suffix == ".css" else []  # pragma: no cover
        else:
            css_files = list(find_css_files(repo_root))

        def file_of(css_file: Path) -> Optional[tuple[list[Symbol], list[Edge]]]:
            """One file's symbols and ``@import`` edges; ``None`` for a file
            skipped (unreadable, or its reading raised)."""
            try:
                source = css_file.read_bytes()
            except (OSError, IOError) as e:  # pragma: no cover
                run.record_failed_file(str(css_file), f"{type(e).__name__}: {e}")  # pragma: no cover
                return None  # pragma: no cover

            rel_path = str(
                css_file.relative_to(repo_root) if repo_root.is_dir() else css_file.name
            )
            # A file whose reading raises is skipped whole: its symbols and
            # edges are gathered on their own and returned last.
            found: Optional[tuple[list[Symbol], list[Edge]]] = None
            with skipping_failed_file(run, rel_path, "symbols"):
                tree = parser.parse(source)
                # Import edges start at the file node the pipeline keeps
                # (``css:<path>:1-1:file:file``); an id with the path in the
                # name slot would match no node, and finalize would turn it
                # into a phantom external_symbol src (WI-popak-mopad).
                file_symbol_id = make_file_id("css", rel_path)
                file_symbols: list[Symbol] = []
                file_edges: list[Edge] = []
                # Process the tree
                _process_css_tree(
                    tree.root_node, file_symbols, file_edges, rel_path, source, file_symbol_id,
                    run_id=run.execution_id,
                    local_import_id=_local_import_resolver(repo_root, css_file),
                )
                found = (file_symbols, file_edges)
            return found

        # A file's symbols and edges read only the file (and whether the
        # files it imports are on disk), so forked workers may share the
        # files out (``files_in_workers``); they are added in file order.
        # With max_files the loop stops early, and runs serially.
        outcomes = files_in_workers(css_files, file_of, run) if max_files is None else None
        for index, css_file in enumerate(css_files):
            if max_files is not None and files_analyzed >= max_files:
                break  # pragma: no cover

            found = file_outcome(outcomes, index, css_file, file_of, run)
            if found is None:
                files_skipped += 1
                continue
            symbols.extend(found[0])
            edges.extend(found[1])
            files_analyzed += 1

        run.files_analyzed = files_analyzed
        run.files_skipped = files_skipped
        run.duration_ms = int((_time.time() - start_time) * 1000)
        run.warnings = warnings_list

        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            run=run,
        )


_analyzer = CSSAnalyzer()


def is_css_tree_sitter_available() -> bool:
    """Check if tree-sitter-css is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("css")
def analyze_css_files(root: Path) -> AnalysisResult:
    """Analyze CSS files in a directory.

    Args:
        root: Directory to analyze (can be a file path for single file)

    Returns:
        AnalysisResult containing symbols and edges
    """
    return _analyzer.analyze(root)
