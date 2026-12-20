# SPDX-License-Identifier: AGPL-3.0-or-later
"""Astro component analyzer using tree-sitter.

Astro is a modern web framework for building content-focused websites.
.astro files are component files with a frontmatter section (JavaScript),
HTML template, optional script, and optional style sections.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Extracts frontmatter imports, variables, component refs, slots, directives
2. Pass 2: Re-runs the same per-file extractor and keeps only its edges. The
   base class hands Pass 2 no Pass-1 state to carry edges in, so each file is
   extracted twice; both runs see the same tree and mint the same edges.

Every ``Symbol.path``, id path slot and edge ``src`` uses the ``rel_path`` the
base class computes against the analysis root, unchanged -- the same path every
sibling analyzer stamps for the same tree, so path-keyed joins (file anchors,
per-path centrality) line up. The extractor never re-derives a root from the
absolute file path: that reconstruction was off by one and prefixed every astro
path with the root directory's own name (WI-pifus).

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Astro-specific
extraction logic.

Symbols Extracted
-----------------
- **Variables** (``variable``): const/let/var declarations in frontmatter
- **Slots** (``slot``): Slot elements in template
- **Client directives** (``directive``): Hydration directives
  (client:load, etc.) on component tags, named by component and directive
  (``Card:client:load``); the directive alone is the signature

Edges Extracted
---------------
- **imports** (frontmatter): one per default import of a ``.astro`` path,
  from the file id to the imported file's node when the path is relative
  and the file is in the tree, else to the module-import placeholder
  ``astro:{import_path}:0-0:module:module`` (``_import_dst``), with
  ``import_name`` / ``import_path`` in meta. The former per-import
  Symbol is no longer emitted (audit-findings 0010, WI-kunag).
- **imports** (component use): one per capitalized template tag, from the
  file id to the same target as the frontmatter edge (or a dangling
  ``astro:component:{tag}:0-0:{tag}:component`` id when no import names
  it), with ``component_name``, ``client_directive`` and ``attributes`` in
  meta. This replaces the former per-reference ``component_ref`` Symbol
  (audit-findings 0011). ADR-0023 §6 folded the former
  `imports_component` type into canonical `imports`.

Identity
--------
Every symbol mints ``make_doc_symbol_ids`` from its own name, so the
id's name slot is the sanitized name (ADR-0036 Ruling 1). A frontmatter variable is
file-level; a slot and a client directive hash the tag names of the elements
around their own element (``div``, ``main/section`` ...), so ``<slot name="h">``
in a ``<div>`` and in a ``<section>`` are two identities and deleting the first
moves nothing (INV-punig; ADR-0035 §1, scheme v9). Two identical slots in one
element chain are a same-scope tie.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Astro components have a unique frontmatter/template structure
- Component imports reveal dependencies
- Client directives indicate hydration strategy
- Understanding component hierarchy is key for Astro projects
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    ancestor_labels,
    FileAnalysis,
    html_element_tag,
    make_doc_symbol_ids,
    make_file_id,
    make_module_import_dst,
    TreeSitterAnalyzer,
)
from hypergumbo_core.analyze.file_records import file_reference_dst
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.base import node_own_text as _get_node_text

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver


PASS_ID = make_pass_id("astro")


def find_astro_files(repo_root: Path) -> list[Path]:
    """Find all Astro component files in the repository, excluding vendor dirs.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    return sorted(_analyzer._find_source_files(repo_root))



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

# Astro client directives
CLIENT_DIRECTIVES = {
    "client:load", "client:idle", "client:visible", "client:media",
    "client:only",
}


class _AstroFileExtractor:
    """Per-file extraction helper for Astro component files.

    Maintains stateful ``_current_imports`` mapping that is populated
    during frontmatter pass and consumed during template pass. A fresh
    instance is created for each file.
    """

    def __init__(self, rel_path: str, run_id: str, file_path: Path) -> None:
        # WI-pifus: the path is the one the base class computed against the
        # analysis root (``source_file.relative_to(repo_root)``), taken as
        # given. Re-deriving a root from the absolute path is how this
        # analyzer once landed one directory too high.
        self.rel_path = rel_path
        # The file on disk, to check that a relative import names a file
        # that exists; ids are still built from ``rel_path`` alone.
        self.file_path = file_path
        self._symbols: list[Symbol] = []
        self._edges: list[Edge] = []
        self._execution_id = run_id
        self._current_imports: dict[str, str] = {}  # component name -> import path

    def extract(
        self, tree: "tree_sitter.Tree", content: bytes
    ) -> tuple[list[Symbol], list[Edge]]:
        """Extract symbols and edges from a single Astro file."""
        self._current_imports = {}
        self._symbols = []
        self._edges = []

        # First pass: extract frontmatter imports
        self._extract_frontmatter_pass(tree.root_node, content)

        # Second pass: extract template content
        self._extract_template_pass(tree.root_node)

        # An import yields a frontmatter edge and one edge per tag that uses
        # the component, and all of them name one target (``_import_dst``).
        # Edge dedup keeps the FIRST of identical relations and only the call
        # lines of the rest, so the tag edges go first: the survivor is then
        # the one carrying the use site's hydration directive and attributes
        # (its ``component_name`` is the import's name). The frontmatter edge
        # of a component no tag uses is alone, and stays.
        self._edges.sort(key=lambda edge: "component_name" not in (edge.meta or {}))

        return self._symbols, self._edges

    def _import_dst(self, import_path: str) -> str:
        """Where an ``imports`` edge for ``import_path`` ends.

        A relative import of a file in the tree ends on that file's node
        (``file_reference_dst``). Anything else, an alias (``@components/``)
        or a missing file, ends on the canonical module-import placeholder.
        It is never a file id built from the raw import string: the path slot
        of ``astro:../components/Hero.astro:1-1:file:file`` names no file, yet
        the orchestrator minted a ``kind="file"`` node for it.
        """
        return file_reference_dst(
            "astro", self.file_path, Path(self.rel_path).as_posix(), import_path,
        ) or make_module_import_dst("astro", import_path)

    def _extract_frontmatter_pass(
        self, node: "tree_sitter.Node", content: bytes
    ) -> None:
        """First pass: extract frontmatter content to populate imports."""
        if node.type == "frontmatter":
            self._extract_frontmatter(node, content)

        for child in node.children:
            self._extract_frontmatter_pass(child, content)

    def _extract_template_pass(
        self, node: "tree_sitter.Node"
    ) -> None:
        """Second pass: extract template content."""
        if node.type == "element":
            self._process_element(node)
            # Recurse into element children but skip already-processed tags
            for child in node.children:
                if child.type not in ("start_tag", "self_closing_tag"):
                    self._extract_template_pass(child)
            return

        for child in node.children:
            self._extract_template_pass(child)

    def _extract_frontmatter(
        self, node: "tree_sitter.Node", content: bytes
    ) -> None:
        """Extract imports and variables from frontmatter."""
        # Find frontmatter_js_block
        for child in node.children:
            if child.type == "frontmatter_js_block":
                js_content = _get_node_text(child)
                base_line = child.start_point[0] + 1
                self._parse_frontmatter_js(js_content, base_line)
                break

    def _parse_frontmatter_js(
        self, js_content: str, base_line: int
    ) -> None:
        """Parse JavaScript content in frontmatter."""
        rel_path = self.rel_path

        # Extract imports
        import_pattern = re.compile(
            r"import\s+(?:(\w+)|{\s*([^}]+)\s*})\s+from\s+['\"]([^'\"]+)['\"]",
            re.MULTILINE,
        )

        for _line_offset, line in enumerate(js_content.split("\n")):
            for match in import_pattern.finditer(line):
                default_import = match.group(1)
                named_imports = match.group(2)
                import_path = match.group(3)

                # Track Astro component imports
                if import_path.endswith(".astro"):
                    if default_import:
                        self._current_imports[default_import] = import_path
                        # ADR-0027 Cluster E sub-case (b) shape 3
                        # (audit-findings 0010, WI-kunag): drop the per-import
                        # Symbol and emit a companion `imports` Edge so the
                        # frontmatter-import relationship keeps representation.
                        # ``src`` is the .astro file id; ``dst`` is a 5-part
                        # dangling id naming the imported component module.
                        # The Cluster F component_ref imports edge in
                        # ``_create_component_edge`` is a separate concern (it
                        # links the JSX/HTML use-site to the component); this
                        # edge represents the frontmatter ``import …`` syntax.
                        line_num = base_line + _line_offset
                        self._edges.append(Edge.create(
                            src=make_file_id("astro", str(rel_path)),
                            dst=self._import_dst(import_path),
                            edge_type="imports",
                            line=line_num,
                            origin=PASS_ID,
                            origin_run_id=self._execution_id,
                            evidence_type="import",
                            meta={
                                "import_name": default_import,
                                "import_path": import_path,
                            },
                        ))

                    if named_imports:
                        for name in named_imports.split(","):
                            name = name.strip()
                            if name and name[0].isupper():
                                self._current_imports[name] = import_path

        # Extract const/let/var declarations
        var_pattern = re.compile(
            r"(?:const|let|var)\s+(\w+)\s*=",
            re.MULTILINE,
        )

        for line_offset, line in enumerate(js_content.split("\n")):
            for match in var_pattern.finditer(line):
                var_name = match.group(1)
                line_num = base_line + line_offset

                span = Span(
                    start_line=line_num,
                    start_col=match.start(),
                    end_line=line_num,
                    end_col=match.end(),
                )

                # INV-dulah: node.id (byte-identical, zero-change) and the
                # canonical stable_id are now minted together from one arg set
                # by make_doc_symbol_ids, so they can never drift.
                symbol_id, stable_id = make_doc_symbol_ids(
                    "astro", str(rel_path), "variable", var_name,
                    span.start_line, span.end_line,
                )

                symbol = Symbol(
                    id=symbol_id,
                    stable_id=stable_id,
                    name=var_name,
                    kind="variable",
                    language="astro",
                    path=str(rel_path),
                    span=span,
                    origin=PASS_ID,
                    signature=f"const {var_name}",
                    meta={"section": "frontmatter"},
                )
                self._symbols.append(symbol)

    def _process_element(self, node: "tree_sitter.Node") -> None:
        """Process an element node."""
        for child in node.children:
            if child.type == "start_tag":
                self._process_tag(child)
                break
            elif child.type == "self_closing_tag":
                self._process_tag(child)
                break

    def _process_tag(self, node: "tree_sitter.Node") -> None:
        """Process a tag node (start_tag or self_closing_tag)."""
        tag_name = ""
        client_directive = ""
        attributes: list[str] = []

        for child in node.children:
            if child.type == "tag_name":
                tag_name = _get_node_text(child)
            elif child.type == "attribute":
                attr_name = ""
                for attr_child in child.children:
                    if attr_child.type == "attribute_name":
                        attr_name = _get_node_text(attr_child)
                        break

                attributes.append(attr_name)

                # Check for client directives
                if attr_name.startswith("client:"):
                    client_directive = attr_name

        if not tag_name:
            return  # pragma: no cover

        rel_path = self.rel_path
        line = node.start_point[0] + 1
        # The elements this tag sits inside: the scope chain of its directive
        # and slot (INV-punig, scheme v9).
        element = node.parent
        enclosing = ancestor_labels(element, html_element_tag) if element is not None else []

        # Check if this is a component reference (capitalized)
        if tag_name[0].isupper():
            import_path = self._current_imports.get(tag_name, "")

            # Cluster F per audit-findings 0011: per-reference component_ref
            # Symbol was redundant (dst-kind leakage of imports Edge). Edge
            # src is now the source-file id; the component name and source
            # path move to Edge.meta. The Edge is emitted unconditionally —
            # when import_path is empty (unresolved local reference), dst
            # is a 5-part dangling component id so the relationship keeps
            # representation in the graph.
            if import_path:
                edge_dst = self._import_dst(import_path)
            else:
                edge_dst = f"astro:component:{tag_name}:0-0:{tag_name}:component"
            edge = Edge.create(
                src=make_file_id("astro", str(rel_path)),
                dst=edge_dst,
                edge_type="imports",
                line=line,
                origin=PASS_ID,
                origin_run_id=self._execution_id,
                evidence_type="import",
                # ADR-0039: the component reference is certain, so it
                # derives the import base; an unimported tag names no import
                # and is unresolved (ADR-0037). It was 0.95 / 0.6.
                is_resolved=bool(import_path),
                meta={
                    "import_path": import_path,
                    "source_path": str(rel_path),
                    "component_name": tag_name,
                    "client_directive": client_directive,
                    "attributes": attributes,
                },
            )
            self._edges.append(edge)

            # Create symbol for client directive if present
            if client_directive:
                directive_span = Span(
                    start_line=line,
                    start_col=node.start_point[1],
                    end_line=node.end_point[0] + 1,
                    end_col=node.end_point[1],
                )

                # INV-dulah: node.id (byte-identical, zero-change) and the
                # canonical stable_id are now minted together from one arg set
                # by make_doc_symbol_ids, so they can never drift.
                # The name is the string both ids are minted from, the
                # component and its directive (``Card:client:load``), so the
                # id's name slot is the sanitized name (ADR-0036 Ruling 1;
                # WI-funip). The directive alone is the signature.
                directive_name = f"{tag_name}:{client_directive}"
                directive_id, directive_stable_id = make_doc_symbol_ids(
                    "astro", str(rel_path), "directive", directive_name,
                    directive_span.start_line, directive_span.end_line, scope=enclosing,
                )

                directive_symbol = Symbol(
                    id=directive_id,
                    stable_id=directive_stable_id,
                    name=directive_name,
                    kind="directive",
                    language="astro",
                    path=str(rel_path),
                    span=directive_span,
                    origin=PASS_ID,
                    signature=client_directive,
                    meta={"element": tag_name, "directive_type": "client"},
                )
                self._symbols.append(directive_symbol)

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

            slot_sig = '<slot name="' + slot_name + '">' if slot_name != "default" else "<slot>"

            # INV-dulah: node.id (byte-identical, zero-change) and the
            # canonical stable_id are now minted together from one arg set
            # by make_doc_symbol_ids, so they can never drift.
            symbol_id, stable_id = make_doc_symbol_ids(
                "astro", str(rel_path), "slot", slot_name,
                span.start_line, span.end_line, scope=enclosing,
            )

            symbol = Symbol(
                id=symbol_id,
                stable_id=stable_id,
                name=slot_name,
                kind="slot",
                language="astro",
                path=str(rel_path),
                span=span,
                origin=PASS_ID,
                signature=slot_sig,
                meta={"is_default": slot_name == "default"},
            )
            self._symbols.append(symbol)


class AstroAnalyzer(TreeSitterAnalyzer):
    """Astro component analyzer using tree-sitter-language-pack."""

    lang = "astro"
    file_patterns: ClassVar[list[str]] = ["*.astro"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "astro"
    create_file_symbols = False

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract symbols from an Astro file.

        Uses _AstroFileExtractor to handle the stateful frontmatter/template
        two-pass extraction per file. The extractor also mints the edges
        (canonical `imports`); this pass discards them and
        ``extract_edges_from_file`` re-runs the extractor to return them.
        """
        analysis = FileAnalysis()

        extractor = _AstroFileExtractor(rel_path, run.execution_id, file_path)
        symbols, _ = extractor.extract(tree, source)
        analysis.symbols = symbols
        for sym in symbols:
            analysis.symbol_by_name[sym.name] = sym
        return analysis

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Re-run the per-file extractor and return its edges.

        The base class carries no Pass-1 edges into Pass 2, so the extraction
        ``extract_symbols_from_file`` already did is repeated here.
        """
        extractor = _AstroFileExtractor(rel_path, run.execution_id, file_path)
        _, edges = extractor.extract(tree, source)
        return edges


_analyzer = AstroAnalyzer()


def is_astro_tree_sitter_available() -> bool:
    """Check if tree-sitter-astro is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("astro", language_state="no_taxonomy_spec")  # WI-futin
def analyze_astro(repo_root: Path) -> AnalysisResult:
    """Analyze Astro component files in a repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult containing extracted symbols and edges
    """
    return _analyzer.analyze(repo_root)
