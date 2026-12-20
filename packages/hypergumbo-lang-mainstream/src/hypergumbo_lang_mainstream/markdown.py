# SPDX-License-Identifier: AGPL-3.0-or-later
"""Markdown documentation analyzer using tree-sitter.

Markdown is the standard format for README files, documentation, and API
references in most software projects. Understanding documentation structure
helps with project navigation and knowledge extraction.

How It Works
------------
Uses the TreeSitterAnalyzer base class with the tree-sitter-markdown grammar
from tree-sitter-language-pack. Single-pass for symbols; edges (internal links)
are collected during symbol extraction and flushed via post_process.

1. extract_symbols_from_file: walks AST to find headings, code blocks, and
   paragraph links (using regex on paragraph inline content)
2. post_process: flushes accumulated link edges into the final edge list
3. _find_source_files: overridden for *.md + *.markdown with dedup

Link destinations are reshaped by ``_make_link_dst_id`` into a 5-part
external symbol id rather than being used raw: a bare URL in the id would
land in the language slot when ``ir.create_boundary_nodes`` mints the
boundary node (WI-diruj). A link's destination is read as CommonMark reads
it (``_link_destination``: past leading whitespace and a line ending, up to
any title), and its text with each whitespace run made one space
(``_link_text``), so a link wrapped across lines yields no id holding a
newline and no edge to an empty path (WI-zolat). Every emitted symbol also carries a canonical
sha256 ``stable_id`` from ``make_doc_stable_id``, scoped by the titles of the
sections it sits in (``_section_scope``; the grammar nests one ``section`` per
heading level): ``## Details`` under ``# Alpha`` and under ``# Beta``, and
the code blocks and links inside them, are distinct identities, and deleting
the first parent moves nothing (INV-punig; ADR-0035 §1, scheme v9). Two
same-titled headings, or two same-language code blocks, in one section are a
same-scope tie.

Symbols Extracted
-----------------
- **Sections**: Document sections with heading levels (h1-h6)
- **Code blocks**: Fenced code blocks with language annotations
- **Links**: Internal and external links

Edges Extracted
---------------
- **references** (``meta['ref_construct']='markdown_link'``): links from a
  document to referenced targets. Emitted only for repo-internal targets;
  the bespoke ``links_to`` type was folded onto ``references``.

Why This Design
---------------
- README.md is often the first file developers read
- Section structure reveals documentation organization
- Code blocks show examples and usage patterns
- Links indicate related documentation and resources
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import AnalysisRun, Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    make_doc_stable_id,
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    ancestor_labels,
    iter_tree,
    make_symbol_id,
    node_text,
)
from hypergumbo_core.analyze.registry import register_analyzer

if TYPE_CHECKING:
    import tree_sitter


PASS_ID = make_pass_id("markdown")

# Regex for markdown links: [text](url)
_LINK_PATTERN = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")


def _heading_text(heading: "tree_sitter.Node", source: bytes) -> str:
    """The title an ATX heading carries (``Details`` in ``## Details``)."""
    for child in heading.children:
        if child.type == "inline":
            return node_text(child, source).strip()
    return ""


def _section_scope(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The titles of the sections ``node`` sits in, outermost first.

    tree-sitter-markdown nests a ``section`` per ATX heading level, so the
    chain is ``ancestor_labels`` over the sections, each labelled by its
    heading. A setext heading's section holds nothing else in this grammar
    and contributes no label.
    """
    def label_of(ancestor: "tree_sitter.Node") -> Optional[str]:
        if ancestor.type != "section":
            return None
        first = ancestor.children[0] if ancestor.children else None
        if first is None or first.type != "atx_heading":
            return None
        return _heading_text(first, source) or None
    return ancestor_labels(node, label_of)


#: A link title after the destination: ``"..."``, ``'...'`` or ``(...)``.
_DESTINATION_AND_TITLE = re.compile(
    r"""(\S+)\s+("[^"]*"|'[^']*'|\([^)]*\))""", re.DOTALL,
)


def _link_destination(raw: str) -> str:
    """The destination of an inline link, from what its parentheses hold.

    CommonMark lets whitespace, one line ending included, sit before the
    destination, and lets a quoted title follow it after whitespace
    (``[t](guide.md "Title")``); a destination written in ``<...>`` may hold
    spaces. Taken raw, a destination wrapped onto the next line began with a
    newline: it read as internal and became an edge dst whose path slot held
    the newline (poetry), and a title became part of the path (WI-zolat).

    Text that is neither of those shapes is kept whole, each whitespace run
    made one space: a Hugo shortcode (``{{< relref "cli#install" >}}``, all
    over poetry's docs) is a destination only after the site generator runs,
    and splitting it at its first blank would fold every one onto ``{{<``.
    ``""`` when the parentheses hold nothing.
    """
    text = raw.strip()
    if text.startswith("<"):
        end = text.find(">")
        return text[1:end] if end != -1 else ""
    titled = _DESTINATION_AND_TITLE.fullmatch(text)
    if titled:
        return titled.group(1)
    return " ".join(text.split())


def _link_text(raw: str) -> str:
    """Link text with each whitespace run, line endings included, one space.

    A line ending inside link text is a soft break, rendered as a space, so
    ``[Git source control management\\ntools](...)`` is one name however
    the paragraph is wrapped: no node id holds a newline, and re-wrapping the
    paragraph leaves the link's stable_id alone (WI-zolat).
    """
    return " ".join(raw.split())


def _point_at(source: bytes, offset: int) -> tuple[int, int]:
    """The 1-based line and the 0-based byte column of ``offset``.

    Links are found by a regex over a paragraph's inline text, which may run
    over several lines (and, in a quote or a list item, holds each line's
    ``>`` or indent prefix). A link sits where its own ``[`` is: reading the
    line from the paragraph put every link on the paragraph's first line,
    so two links of one paragraph shared that line's node id (WI-pinap).
    The column counts bytes, as tree-sitter's points do.
    """
    line_start = source.rfind(b"\n", 0, offset) + 1
    return source.count(b"\n", 0, offset) + 1, offset - line_start


def _make_link_dst_id(url: str) -> str:
    """Build a properly-formed external symbol id for a markdown link target.

    The link target (e.g. ``../../AGENTS.md#section``) cannot be used directly
    as an Edge ``dst`` — ``ir.create_boundary_nodes`` parses the id as
    ``{lang}:{path}:{span}:{name}:{kind}`` to synthesize external boundary
    nodes, and a raw URL would land in the language slot (WI-diruj).

    Strips the anchor fragment for file identity, derives the basename for the
    name slot, and replaces colons in the path with ``_`` so the 5-part shape
    is preserved even on URLs containing ``:``.
    """
    target_path = url.split("#", 1)[0] or url
    safe_path = target_path.replace(":", "_")
    name = Path(target_path).name or target_path or url
    safe_name = name.replace(":", "_")
    return make_symbol_id("markdown", safe_path, 0, 0, safe_name, "doc_link")


def find_markdown_files(repo_root: Path) -> list[Path]:
    """Find all markdown files in the repository."""
    files = list(find_files(repo_root, ["*.md"]))
    files.extend(find_files(repo_root, ["*.markdown"]))
    return sorted(set(files))


class MarkdownAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based markdown documentation analyzer.

    Uses tree-sitter-markdown from the language-pack to extract document
    structure: headings (sections), fenced code blocks, and inline links.

    Edges for internal links are collected during symbol extraction (Pass 1)
    and flushed into the result via ``post_process``, since link symbols and
    their edges are tightly coupled (the symbol ID is the edge source).

    Overrides ``_find_source_files`` because markdown files use two extensions
    (*.md and *.markdown) that need deduplication.
    """

    lang = "markdown"
    file_patterns: ClassVar[list[str]] = ["*.md", "*.markdown"]
    language_pack_name = "markdown"

    def analyze(
        self, repo_root: Path, max_files: Optional[int] = None
    ) -> AnalysisResult:
        """Reset pending edges and delegate to the base class."""
        self._pending_edges: list[Edge] = []
        return super().analyze(repo_root, max_files)

    #: Pass 1 of a file only appends the file's link edges to
    #: ``_pending_edges``, so it may run in forked workers; Pass 2 keeps
    #: nothing of its own.
    declares_pass1_state: ClassVar[bool] = True
    #: Pass 2 reads the run's state from ``self`` as Pass 1 left it. Pass 2 may
    #: run in forked workers.
    declares_pass2_facts: ClassVar[bool] = True

    def fresh_pass1_state(self) -> list[Edge]:
        self._pending_edges = []
        return self._pending_edges

    def merge_pass1_state(self, state: list[Edge]) -> None:
        self._pending_edges.extend(state)


    def _find_source_files(self, repo_root: Path) -> Iterator[Path]:
        """Yield markdown files (*.md and *.markdown, deduplicated)."""
        yield from find_markdown_files(repo_root)

    def extract_symbols_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        run: AnalysisRun,
    ) -> FileAnalysis:
        """Extract headings, code blocks, and links from a markdown file.

        Walks the AST iteratively. For paragraph nodes, uses regex to extract
        inline links. Internal link edges are accumulated on self._pending_edges
        for flushing in post_process.
        """
        analysis = FileAnalysis()

        for node in iter_tree(tree.root_node):
            if node.type == "atx_heading":
                self._extract_heading(node, source, rel_path, run, analysis)
            elif node.type == "fenced_code_block":
                self._extract_code_block(node, source, rel_path, run, analysis)
            elif node.type == "paragraph":
                self._extract_links_from_paragraph(
                    node, source, rel_path, run, analysis,
                )

        return analysis

    def post_process(
        self,
        symbols: list[Symbol],
        edges: list[Edge],
        usage_contexts: list,
        run: AnalysisRun,
    ) -> tuple[list[Symbol], list[Edge], list]:
        """Flush accumulated link edges into the final edge list."""
        edges.extend(self._pending_edges)
        return symbols, edges, usage_contexts

    # -- Extraction helpers ---------------------------------------------------

    def _extract_heading(
        self,
        node: "tree_sitter.Node",
        source: bytes,
        rel_path: str,
        run: AnalysisRun,
        analysis: FileAnalysis,
    ) -> None:
        """Extract a heading/section symbol."""
        level = 0
        text = _heading_text(node, source)

        for child in node.children:
            if child.type.startswith("atx_h") and child.type.endswith("_marker"):
                level = len(node_text(child, source).strip())

        if not text:
            return  # an empty ``#``: no title to name the section by

        line = node.start_point[0] + 1
        symbol_id = make_symbol_id(
            "markdown", rel_path, line, node.end_point[0] + 1, text, "section",
        )

        span = Span(
            start_line=line,
            start_col=node.start_point[1],
            end_line=node.end_point[0] + 1,
            end_col=node.end_point[1],
        )

        symbol = Symbol(
            id=symbol_id,
            # Canonical sha256 stable_id scoped by the enclosing sections'
            # titles (its own section, the heading's parent, is left out):
            # ``## Details`` under ``# Alpha`` and under ``# Beta`` are two
            # identities (INV-punig, scheme v9).
            stable_id=make_doc_stable_id(
                "markdown", str(rel_path), "section", text, line,
                node.end_point[0] + 1,
                _section_scope(node.parent, source) if node.parent is not None else (),
            ),
            name=text,
            kind="section",
            language="markdown",
            path=str(rel_path),
            span=span,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            signature=f"{'#' * level} {text}",
            meta={
                "level": level,
                "is_api": "api" in text.lower() or "reference" in text.lower(),
                "is_usage": "usage" in text.lower() or "example" in text.lower(),
                "is_install": "install" in text.lower() or "setup" in text.lower(),
            },
        )
        analysis.symbols.append(symbol)

    def _extract_code_block(
        self,
        node: "tree_sitter.Node",
        source: bytes,
        rel_path: str,
        run: AnalysisRun,
        analysis: FileAnalysis,
    ) -> None:
        """Extract a fenced code block symbol."""
        language = ""
        content = ""

        for child in node.children:
            if child.type == "info_string":
                info = node_text(child, source).strip()
                language = info.split()[0] if info else ""
            elif child.type == "code_fence_content":
                content = node_text(child, source)

        line = node.start_point[0] + 1
        symbol_id = make_symbol_id(
            "markdown", rel_path, line, node.end_point[0] + 1,
            f"code:{language or 'text'}", "code_block",
        )

        span = Span(
            start_line=line,
            start_col=node.start_point[1],
            end_line=node.end_point[0] + 1,
            end_col=node.end_point[1],
        )

        loc = len(content.strip().split("\n")) if content.strip() else 0

        symbol = Symbol(
            id=symbol_id,
            # Canonical sha256 stable_id over the same name-slot the id used
            # (f"code:{language or 'text'}"), scoped by the sections the
            # block sits in; two same-language blocks in one section are a
            # same-scope tie.
            stable_id=make_doc_stable_id(
                "markdown", str(rel_path), "code_block",
                f"code:{language or 'text'}", line, node.end_point[0] + 1,
                _section_scope(node, source),
            ),
            name=f"code:{language}" if language else "code",
            kind="code_block",
            language="markdown",
            path=str(rel_path),
            span=span,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            signature=f"```{language}" if language else "```",
            meta={
                "code_language": language,
                "line_span": loc,
                "is_example": loc > 0,
            },
        )
        analysis.symbols.append(symbol)

    def _extract_links_from_paragraph(
        self,
        node: "tree_sitter.Node",
        source: bytes,
        rel_path: str,
        run: AnalysisRun,
        analysis: FileAnalysis,
    ) -> None:
        """Extract links from paragraph content using regex.

        Creates link symbols for all links, and edges for internal links.
        Edges are accumulated on self._pending_edges for post_process.
        """
        inline = next((c for c in node.children if c.type == "inline"), None)
        content = node_text(inline, source) if inline is not None else ""

        if inline is None or not content:
            return  # pragma: no cover

        scope = _section_scope(node, source)

        for match in _LINK_PATTERN.finditer(content):
            text = _link_text(match.group(1))
            url = _link_destination(match.group(2))
            if not text and not url:
                continue  # ``[]( )`` links nothing and has no name

            line, start_col = _point_at(
                source, inline.start_byte + len(content[:match.start()].encode()),
            )
            end_line, end_col = _point_at(
                source, inline.start_byte + len(content[:match.end()].encode()),
            )
            # An empty-text link is named by its whole URL: the name, the
            # id's name slot and the stable id read one value (WI-pinap; the
            # slot and the hash read ``url[:20]``, so two links whose URLs
            # share 20 characters tied).
            name = text or url
            symbol_id = make_symbol_id(
                "markdown", rel_path, line, end_line, name, "link",
            )

            span = Span(
                start_line=line,
                start_col=start_col,
                end_line=end_line,
                end_col=end_col,
            )

            is_internal = bool(url) and (
                url.startswith("./") or url.startswith("../") or (
                    not url.startswith("http") and not url.startswith("#")
                )
            )
            is_anchor = url.startswith("#")
            is_external = url.startswith("http://") or url.startswith("https://")

            symbol = Symbol(
                id=symbol_id,
                # Canonical sha256 stable_id over the same name the id's
                # slot holds, scoped by the enclosing sections.
                stable_id=make_doc_stable_id(
                    "markdown", str(rel_path), "link", name, line,
                    end_line, scope,
                ),
                name=name,
                kind="link",
                language="markdown",
                path=str(rel_path),
                span=span,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                signature=f"[{text}]({url[:30]}{'...' if len(url) > 30 else ''})",
                meta={
                    "url": url,
                    "is_internal": is_internal,
                    "is_anchor": is_anchor,
                    "is_external": is_external,
                },
            )
            analysis.symbols.append(symbol)

            if is_internal:
                edge = Edge.create(
                    src=symbol_id,
                    dst=_make_link_dst_id(url),
                    edge_type="references",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="link",
                    meta={"ref_construct": "markdown_link"},
                )
                self._pending_edges.append(edge)


_analyzer = MarkdownAnalyzer()


def is_markdown_tree_sitter_available() -> bool:
    """Check if tree-sitter-markdown is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("markdown")
def analyze_markdown(repo_root: Path) -> AnalysisResult:
    """Analyze markdown documentation files in a repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult containing extracted symbols and edges
    """
    return _analyzer.analyze(repo_root)
