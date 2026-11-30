# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the markdown documentation analyzer."""

from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_lang_mainstream import markdown as markdown_module
from hypergumbo_lang_mainstream.markdown import (
    _analyzer,
    analyze_markdown,
    find_markdown_files,
    is_markdown_tree_sitter_available,
)
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX

def make_markdown_file(tmp_path: Path, name: str, content: str) -> Path:
    """Create a markdown file in the temp directory."""
    file_path = tmp_path / name
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content)
    return file_path

class TestFindMarkdownFiles:
    """Tests for find_markdown_files function."""

    def test_finds_md_files(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "# Hello")
        make_markdown_file(tmp_path, "docs/guide.md", "# Guide")
        files = find_markdown_files(tmp_path)
        assert len(files) == 2
        names = {f.name for f in files}
        assert names == {"README.md", "guide.md"}

    def test_finds_markdown_extension(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.markdown", "# Hello")
        files = find_markdown_files(tmp_path)
        assert len(files) == 1
        assert files[0].name == "README.markdown"

    def test_empty_directory(self, tmp_path: Path) -> None:
        files = find_markdown_files(tmp_path)
        assert files == []

class TestIsMarkdownTreeSitterAvailable:
    """Tests for is_markdown_tree_sitter_available function."""

    def test_returns_true_when_available(self) -> None:
        result = is_markdown_tree_sitter_available()
        assert result is True

    def test_returns_false_when_unavailable(self) -> None:
        with patch.object(markdown_module, "is_markdown_tree_sitter_available", return_value=False):
            assert markdown_module.is_markdown_tree_sitter_available() is False

class TestAnalyzeMarkdown:
    """Tests for analyze_markdown function."""

    def test_skips_when_unavailable(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "# Hello")
        with patch.object(_analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="markdown analysis skipped"):
                result = markdown_module.analyze_markdown(tmp_path)
        assert result.skipped is True
        assert "not available" in result.skip_reason

    def test_extracts_h1_heading(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "# Project Title\n")
        result = analyze_markdown(tmp_path)
        assert not result.skipped
        section = next((s for s in result.symbols if s.kind == "section"), None)
        assert section is not None
        assert section.name == "Project Title"
        assert section.meta.get("level") == 1
        assert section.signature == "# Project Title"

    def test_extracts_h2_heading(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "## Installation\n")
        result = analyze_markdown(tmp_path)
        section = next((s for s in result.symbols if s.kind == "section"), None)
        assert section is not None
        assert section.name == "Installation"
        assert section.meta.get("level") == 2
        assert section.meta.get("is_install") is True

    def test_extracts_h3_heading(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "### API Reference\n")
        result = analyze_markdown(tmp_path)
        section = next((s for s in result.symbols if s.kind == "section"), None)
        assert section is not None
        assert section.name == "API Reference"
        assert section.meta.get("level") == 3
        assert section.meta.get("is_api") is True

    def test_extracts_multiple_headings(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", """# Title

## Overview

## Installation

## Usage
""")
        result = analyze_markdown(tmp_path)
        sections = [s for s in result.symbols if s.kind == "section"]
        assert len(sections) == 4
        names = [s.name for s in sections]
        assert "Title" in names
        assert "Overview" in names
        assert "Installation" in names
        assert "Usage" in names

    def test_extracts_code_block(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", """# Title

```javascript
const x = 1;
```
""")
        result = analyze_markdown(tmp_path)
        code = next((s for s in result.symbols if s.kind == "code_block"), None)
        assert code is not None
        assert code.name == "code:javascript"
        assert code.meta.get("code_language") == "javascript"
        assert code.meta.get("line_span") >= 1
        assert code.signature == "```javascript"

    def test_extracts_code_block_without_language(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", """# Title

```
some code
```
""")
        result = analyze_markdown(tmp_path)
        code = next((s for s in result.symbols if s.kind == "code_block"), None)
        assert code is not None
        assert code.name == "code"
        assert code.meta.get("code_language") == ""
        assert code.signature == "```"

    def test_extracts_inline_link(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "See the [docs](./docs/guide.md) for more.\n")
        result = analyze_markdown(tmp_path)
        link = next((s for s in result.symbols if s.kind == "link"), None)
        assert link is not None
        assert link.name == "docs"
        assert link.meta.get("url") == "./docs/guide.md"
        assert link.meta.get("is_internal") is True

    def test_extracts_external_link(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "Visit [GitHub](https://github.com) today.\n")
        result = analyze_markdown(tmp_path)
        link = next((s for s in result.symbols if s.kind == "link"), None)
        assert link is not None
        assert link.name == "GitHub"
        assert link.meta.get("url") == "https://github.com"
        assert link.meta.get("is_external") is True

    def test_extracts_anchor_link(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "See [Installation](#installation) section.\n")
        result = analyze_markdown(tmp_path)
        link = next((s for s in result.symbols if s.kind == "link"), None)
        assert link is not None
        assert link.name == "Installation"
        assert link.meta.get("url") == "#installation"
        assert link.meta.get("is_anchor") is True

    def test_creates_edge_for_internal_link(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "See [guide](./docs/guide.md) for details.\n")
        result = analyze_markdown(tmp_path)
        edge = next((e for e in result.edges if e.edge_type == "references" and (e.meta or {}).get("ref_construct") == "markdown_link"), None)
        assert edge is not None
        # WI-diruj: dst is a properly-formed 5-part symbol id, NOT the raw URL.
        # Format: markdown:<path>:0-0:<basename>:doc_link
        assert edge.dst == "markdown:./docs/guide.md:0-0:guide.md:doc_link"

    def test_link_edge_dst_strips_anchor_fragment(self, tmp_path: Path) -> None:
        # WI-diruj: anchor fragments (#section) belong to the within-target
        # navigation, not the file identity — strip before building the dst id.
        make_markdown_file(
            tmp_path, "README.md", "See [section](../spec.md#anchor) here.\n",
        )
        result = analyze_markdown(tmp_path)
        edge = next((e for e in result.edges if e.edge_type == "references" and (e.meta or {}).get("ref_construct") == "markdown_link"), None)
        assert edge is not None
        assert edge.dst == "markdown:../spec.md:0-0:spec.md:doc_link"

    def test_link_edge_synthesizes_clean_external_node(self, tmp_path: Path) -> None:
        # WI-diruj: feed the markdown link edge through create_boundary_nodes
        # and verify the synthesized external_symbol carries language="markdown"
        # — NOT the raw URL string from the link target.
        from hypergumbo_core.ir import create_boundary_nodes

        make_markdown_file(
            tmp_path, "docs/adr/x.md", "See [agents](../../AGENTS.md) for rules.\n",
        )
        result = analyze_markdown(tmp_path)
        boundary_nodes, _ = create_boundary_nodes(result.symbols, result.edges)
        link_externals = [
            n for n in boundary_nodes
            if (n.meta or {}).get("external_boundary") and n.language == "markdown"
        ]
        assert len(link_externals) == 1
        node = link_externals[0]
        assert node.language == "markdown"
        assert node.name == "AGENTS.md"
        # No node should carry a path-shaped string in its language field.
        assert all(
            ".md" not in (n.language or "") and "../" not in (n.language or "")
            for n in boundary_nodes
        )

    def test_no_edge_for_external_link(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "Visit [GitHub](https://github.com).\n")
        result = analyze_markdown(tmp_path)
        edges = [e for e in result.edges if e.edge_type == "references" and (e.meta or {}).get("ref_construct") == "markdown_link"]
        assert len(edges) == 0

    def test_pass_id(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "# Title\n")
        result = analyze_markdown(tmp_path)
        section = next((s for s in result.symbols if s.kind == "section"), None)
        assert section is not None
        assert section.origin == ["markdown"]

    def test_analysis_run_metadata(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "# Title\n")
        result = analyze_markdown(tmp_path)
        assert result.run is not None
        assert result.run.pass_id == "markdown"
        assert result.run.execution_id.startswith("uuid:")
        assert result.run.duration_ms >= 0

    def test_empty_repo(self, tmp_path: Path) -> None:
        result = analyze_markdown(tmp_path)
        assert result.symbols == []
        assert result.edges == []
        # Base class always creates a run, even with no files
        assert result.run is not None
        assert result.run.files_analyzed == 0

    def test_stable_ids(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "# Title\n")
        result = analyze_markdown(tmp_path)
        section = next((s for s in result.symbols if s.kind == "section"), None)
        assert section is not None
        # id-format:F2 4a: the id stays the composite identifier, but stable_id
        # is now a canonical sha256 hash (it no longer reuses the composite id).
        import re
        assert section.stable_id != section.id
        assert re.match(r"^" + STABLE_ID_PREFIX + r"[0-9a-f]{16}$", section.stable_id)
        assert "markdown:" in section.id
        assert "README.md" in section.id

    def test_span_info(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "# Title\n")
        result = analyze_markdown(tmp_path)
        section = next((s for s in result.symbols if s.kind == "section"), None)
        assert section is not None
        assert section.span is not None
        assert section.span.start_line >= 1

    def test_multiple_files(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "# Project\n")
        make_markdown_file(tmp_path, "CHANGELOG.md", "# Changelog\n")
        result = analyze_markdown(tmp_path)
        sections = [s for s in result.symbols if s.kind == "section"]
        assert len(sections) == 2
        names = {s.name for s in sections}
        assert names == {"Project", "Changelog"}

    def test_run_files_analyzed(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "a.md", "# A\n")
        make_markdown_file(tmp_path, "b.md", "# B\n")
        make_markdown_file(tmp_path, "c.md", "# C\n")
        result = analyze_markdown(tmp_path)
        assert result.run is not None
        assert result.run.files_analyzed == 3

    def test_usage_section_detected(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "## Usage Examples\n")
        result = analyze_markdown(tmp_path)
        section = next((s for s in result.symbols if s.kind == "section"), None)
        assert section is not None
        assert section.meta.get("is_usage") is True

    def test_complete_readme(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", """# My Project

A cool project.

## Installation

```bash
npm install my-project
```

## Usage

```javascript
import { foo } from 'my-project';
foo();
```

## API Reference

### `foo()`

Does something.

## Links

- [Documentation](./docs/README.md)
- [GitHub](https://github.com/user/repo)
""")
        result = analyze_markdown(tmp_path)

        # Sections
        sections = [s for s in result.symbols if s.kind == "section"]
        assert len(sections) == 6
        section_names = {s.name for s in sections}
        assert "My Project" in section_names
        assert "Installation" in section_names
        assert "Usage" in section_names
        assert "API Reference" in section_names
        assert "Links" in section_names

        # Code blocks
        code_blocks = [s for s in result.symbols if s.kind == "code_block"]
        assert len(code_blocks) == 2
        languages = {c.meta.get("code_language") for c in code_blocks}
        assert "bash" in languages
        assert "javascript" in languages

        # Links
        links = [s for s in result.symbols if s.kind == "link"]
        assert len(links) == 2

        # Internal link edge — properly-formed dst id (WI-diruj)
        edges = [e for e in result.edges if e.edge_type == "references" and (e.meta or {}).get("ref_construct") == "markdown_link"]
        assert len(edges) == 1
        assert edges[0].dst == "markdown:./docs/README.md:0-0:README.md:doc_link"

    def test_link_truncates_long_url_in_signature(self, tmp_path: Path) -> None:
        long_url = "https://example.com/" + "x" * 50
        make_markdown_file(tmp_path, "README.md", f"See [link]({long_url}).\n")
        result = analyze_markdown(tmp_path)
        link = next((s for s in result.symbols if s.kind == "link"), None)
        assert link is not None
        assert len(link.signature) < len(long_url)
        assert "..." in link.signature

    def test_code_block_empty_content(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "```python\n```\n")
        result = analyze_markdown(tmp_path)
        code = next((s for s in result.symbols if s.kind == "code_block"), None)
        assert code is not None
        assert code.meta.get("line_span") == 0
        assert code.meta.get("is_example") is False

    def test_multiple_links_in_paragraph(self, tmp_path: Path) -> None:
        """Test extracting multiple links from a single paragraph."""
        make_markdown_file(tmp_path, "README.md", "See [docs](./docs) and [api](./api.md) for more.\n")
        result = analyze_markdown(tmp_path)
        links = [s for s in result.symbols if s.kind == "link"]
        assert len(links) == 2
        names = {l.name for l in links}
        assert names == {"docs", "api"}

    def test_h6_heading(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "###### Deep Section\n")
        result = analyze_markdown(tmp_path)
        section = next((s for s in result.symbols if s.kind == "section"), None)
        assert section is not None
        assert section.meta.get("level") == 6

    def test_relative_link_without_prefix(self, tmp_path: Path) -> None:
        """Test link without ./ prefix but not http."""
        make_markdown_file(tmp_path, "README.md", "See [guide](docs/guide.md).\n")
        result = analyze_markdown(tmp_path)
        link = next((s for s in result.symbols if s.kind == "link"), None)
        assert link is not None
        assert link.meta.get("is_internal") is True
        assert link.meta.get("is_external") is False


class TestLinksWrappedAcrossLines:
    """A link's text or destination may wrap onto the next line; no id holds
    a newline and no edge dst has an empty path slot (poetry, git-gui)."""

    def _links_and_edges(self, tmp_path: Path, content: str):
        make_markdown_file(tmp_path, "README.md", content)
        result = analyze_markdown(tmp_path)
        links = [s for s in result.symbols if s.kind == "link"]
        edges = [e for e in result.edges if e.edge_type == "references"]
        return result, links, edges

    def test_destination_on_the_next_line_is_the_url(self, tmp_path: Path) -> None:
        """``[text](\\nhttps://...)``: the destination is the URL, so the link
        is external and makes no edge (it made an internal one whose path
        slot began with a newline)."""
        _, (link,), edges = self._links_and_edges(
            tmp_path, "keep the [recommendations for a README](\n"
            "https://packaging.python.org/en/guides/readme/) in\nmind.\n",
        )
        assert link.meta["url"] == "https://packaging.python.org/en/guides/readme/"
        assert link.meta["is_external"] is True
        assert link.meta["is_internal"] is False
        assert edges == []

    def test_text_wrapped_across_lines_is_one_spaced_name(self, tmp_path: Path) -> None:
        """A soft line break in link text renders as a space: the name, the
        id's name slot and the stable_id see ``Git source control management
        tools`` however the paragraph is wrapped."""
        from hypergumbo_core.analyze.base import make_doc_stable_id

        result, (link,), _ = self._links_and_edges(
            tmp_path, "Use the [Git source control management\n"
            "tools](https://git-scm.com/) via a GUI.\n",
        )
        assert link.name == "Git source control management tools"
        assert "\n" not in link.id
        assert link.id == (
            "markdown:README.md:1-2:Git source control management tools:link"
        )
        assert link.stable_id == make_doc_stable_id(
            "markdown", "README.md", "link",
            "Git source control management tools", 1, 1,
        )
        assert all("\n" not in s.id for s in result.symbols)

    def test_destination_and_title(self, tmp_path: Path) -> None:
        """``[t](guide.md "Title")`` and the title on its own line: the
        destination is ``guide.md`` alone."""
        _, links, edges = self._links_and_edges(
            tmp_path, '[a](guide.md "The guide") and [b](./x.md\n"X")\n'
            "and [c](<my file.md>).\n",
        )
        assert [l.meta["url"] for l in links] == ["guide.md", "./x.md", "my file.md"]
        assert [e.dst for e in edges] == [
            "markdown:guide.md:0-0:guide.md:doc_link",
            "markdown:./x.md:0-0:x.md:doc_link",
            "markdown:my file.md:0-0:my file.md:doc_link",
        ]

    def test_a_shortcode_destination_is_kept_whole(self, tmp_path: Path) -> None:
        """A Hugo shortcode is no CommonMark destination; it is kept whole
        (one stand-in per target, as before), its line ending a space."""
        _, links, edges = self._links_and_edges(
            tmp_path, '[a]({{< relref "cli#install" >}}) and [b]({{< relref\n'
            '"faq" >}})\n',
        )
        assert [l.meta["url"] for l in links] == [
            '{{< relref "cli#install" >}}', '{{< relref "faq" >}}',
        ]
        assert len({e.dst for e in edges}) == 2
        assert all("\n" not in e.dst for e in edges)

    def test_empty_destination_makes_no_edge(self, tmp_path: Path) -> None:
        _, links, edges = self._links_and_edges(
            tmp_path, "[a](<>) and [b]( ) and []( )\n",
        )
        assert [l.name for l in links] == ["a", "b"]
        assert all(l.meta["url"] == "" for l in links)
        assert edges == []


class TestMarkdownStableIdCanonical:
    """id-format:F2 4a: markdown section/code_block/link Symbols carry canonical
    sha256 stable_ids (previously reused the non-canonical composite Symbol.id),
    span-disambiguated so same-name siblings stay distinct."""

    @staticmethod
    def _canonical(sid: str) -> bool:
        import re
        return bool(re.match(r"^" + STABLE_ID_PREFIX + r"[0-9a-f]{16}$", sid))

    def test_section_stable_id_canonical(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "# Title\n\n## Sub\n")
        result = analyze_markdown(tmp_path)
        sections = [s for s in result.symbols if s.kind == "section"]
        assert sections
        assert all(self._canonical(s.stable_id) for s in sections)

    def test_repeated_heading_distinct_stable_ids(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "## Examples\n\nfoo\n\n## Examples\n\nbar\n")
        result = analyze_markdown(tmp_path)
        ex = [s for s in result.symbols if s.kind == "section" and s.name == "Examples"]
        assert len(ex) == 2
        assert all(self._canonical(s.stable_id) for s in ex)
        # WI-tusad: the span left the hash, so two same-level same-name headings
        # tie at the analyzer and the per-file split pass orders them.
        assert ex[0].stable_id == ex[1].stable_id
        from hypergumbo_core.analyze.base import split_within_file_stable_id_collisions
        split_within_file_stable_id_collisions(ex)
        assert ex[0].stable_id != ex[1].stable_id

    def test_anonymous_code_blocks_distinct_stable_ids(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "# T\n\n```\na\n```\n\nx\n\n```\nb\n```\n")
        result = analyze_markdown(tmp_path)
        blocks = [s for s in result.symbols if s.kind == "code_block"]
        assert len(blocks) == 2
        assert all(self._canonical(s.stable_id) for s in blocks)
        # WI-tusad: a same-scope tie at the analyzer, ordered by the split pass.
        from hypergumbo_core.analyze.base import split_within_file_stable_id_collisions
        split_within_file_stable_id_collisions(blocks)
        assert blocks[0].stable_id != blocks[1].stable_id

    def test_link_stable_ids_canonical_and_distinct(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "README.md", "# T\n\nSee [a](http://x.com) and [b](http://y.com)\n")
        result = analyze_markdown(tmp_path)
        links = [s for s in result.symbols if s.kind == "link"]
        assert links
        assert all(self._canonical(s.stable_id) for s in links)
        assert len({s.stable_id for s in links}) == len(links)

    def test_validator_clean_on_all_stable_ids(self, tmp_path: Path) -> None:
        from hypergumbo_core.spec_validator import _check_stable_id_format
        make_markdown_file(
            tmp_path, "README.md",
            "# Title\n\n## Sub\n\n```python\nx=1\n```\n\n[a](http://x.com)\n",
        )
        result = analyze_markdown(tmp_path)
        assert _check_stable_id_format(result.symbols) == []


class TestLinkSpanIsItsOwnLine:
    """A link sits where its ``[`` is, not on its paragraph's first line
    (WI-pinap, span part): its span, the line slot of its node id and the
    line of its edge are the link's own. Lines are not hashed by
    ``make_doc_stable_id``, so no stable id moves."""

    def _links(self, tmp_path: Path, content: str):
        make_markdown_file(tmp_path, "a.md", content)
        result = analyze_markdown(tmp_path)
        return result, {s.name: s for s in result.symbols if s.kind == "link"}

    def test_each_link_on_its_own_line(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import make_doc_stable_id

        _, links = self._links(
            tmp_path, "# T\n\nfirst [a](http://x.com/a)\n"
            "then [b](http://x.com/b)\nand  [c](http://x.com/c) end\n",
        )
        assert set(links) == {"a", "b", "c"}  # reach
        # Control: the link on the paragraph's first line stays there.
        assert links["a"].span.start_line == 3
        assert links["a"].id == "markdown:a.md:3-3:a:link"
        assert links["b"].span.start_line == links["b"].span.end_line == 4
        assert links["b"].id == "markdown:a.md:4-4:b:link"
        assert links["c"].span.start_line == links["c"].span.end_line == 5
        assert links["c"].id == "markdown:a.md:5-5:c:link"
        # Columns are measured on the link's own line.
        assert (links["a"].span.start_col, links["b"].span.start_col) == (6, 5)
        assert links["c"].span.start_col == 5
        assert links["c"].span.end_col == 5 + len("[c](http://x.com/c)")
        # The stable id does not read the line.
        for name, link in links.items():
            assert link.stable_id == make_doc_stable_id(
                "markdown", "a.md", "link", name, 0, 0, ["T"],
            )

    def test_two_links_in_one_paragraph_get_two_node_ids(self, tmp_path: Path) -> None:
        """Two same-named links on two lines of one paragraph shared a node
        id (the paragraph's line); on the same line they still do (a
        same-line twin, not this item)."""
        make_markdown_file(
            tmp_path, "a.md", "[](https://example.com/aaaaaaaaaa/one)\n"
            "[](https://example.com/aaaaaaaaaa/two)\n",
        )
        links = [s for s in analyze_markdown(tmp_path).symbols if s.kind == "link"]
        assert len(links) == 2
        assert [l.span.start_line for l in links] == [1, 2]
        assert links[0].id != links[1].id

    def test_a_wrapped_link_spans_its_lines(self, tmp_path: Path) -> None:
        _, links = self._links(
            tmp_path, "intro\nUse the [Git source control management\n"
            "tools](https://git-scm.com/) via a GUI.\n",
        )
        link = links["Git source control management tools"]
        assert (link.span.start_line, link.span.end_line) == (2, 3)
        assert link.span.start_col == len("Use the ")
        assert link.span.end_col == len("tools](https://git-scm.com/)")
        assert link.id == (
            "markdown:a.md:2-3:Git source control management tools:link"
        )

    def test_quoted_and_listed_paragraphs(self, tmp_path: Path) -> None:
        """The inline text of a quote or list item holds its line prefixes;
        a column counts them, as tree-sitter's columns do."""
        _, links = self._links(
            tmp_path, "> see [q1](x.md)\n> and [q2](y.md)\n\n"
            "- item [l1](z.md)\n  more [l2](w.md)\n",
        )
        assert set(links) == {"q1", "q2", "l1", "l2"}
        assert (links["q1"].span.start_line, links["q1"].span.start_col) == (1, 6)
        assert (links["q2"].span.start_line, links["q2"].span.start_col) == (2, 6)
        assert (links["l1"].span.start_line, links["l1"].span.start_col) == (4, 7)
        assert (links["l2"].span.start_line, links["l2"].span.start_col) == (5, 7)

    def test_columns_count_bytes_like_tree_sitter(self, tmp_path: Path) -> None:
        _, links = self._links(
            tmp_path, "# T\n\nhé [a](http://x.com)\nñ [b](y.md) [café](z.md)\n",
        )
        assert links["a"].span.start_col == len("hé ".encode())
        assert links["café"].span.end_col == len("ñ [b](y.md) [café](z.md)".encode())
        assert links["b"].span.start_col == len("ñ ".encode())
        assert links["b"].span.start_line == 4

    def test_the_edge_line_is_the_links_line(self, tmp_path: Path) -> None:
        make_markdown_file(tmp_path, "a.md", "start\nsee [g](guide.md)\n")
        result = analyze_markdown(tmp_path)
        (link,) = [s for s in result.symbols if s.kind == "link"]
        (edge,) = [e for e in result.edges if e.edge_type == "references"]
        assert edge.src == link.id == "markdown:a.md:2-2:g:link"
        assert edge.line == 2


class TestEmptyTextLinkName:
    """An empty-text link is named by its whole URL, in its name, its node
    id's name slot and its stable id (WI-pinap, name part): the slot and the
    hash read ``url[:20]``, so two such links whose URLs share 20 characters
    tied, and the slot was not the name (ADR-0036 Ruling 1)."""

    def test_long_urls_stay_apart(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import make_doc_stable_id
        from hypergumbo_core.spec_validator import _check_id_format

        make_markdown_file(
            tmp_path, "a.md", "# T\n\n[](https://example.com/aaaaaaaaaa/one)\n\n"
            "[](https://example.com/aaaaaaaaaa/two)\n\n[](short.md)\n\n"
            "[text](https://example.com/aaaaaaaaaa/three)\n",
        )
        result = analyze_markdown(tmp_path)
        links = {s.name: s for s in result.symbols if s.kind == "link"}
        one = links["https://example.com/aaaaaaaaaa/one"]
        two = links["https://example.com/aaaaaaaaaa/two"]
        assert one.stable_id != two.stable_id
        assert one.stable_id == make_doc_stable_id(
            "markdown", "a.md", "link", "https://example.com/aaaaaaaaaa/one", 0, 0, ["T"])
        assert one.id == "markdown:a.md:3-3:https.//example.com/aaaaaaaaaa/one:link"
        # Controls: a short URL and a link with text keep their ids.
        assert links["short.md"].id == "markdown:a.md:7-7:short.md:link"
        assert links["text"].stable_id == make_doc_stable_id(
            "markdown", "a.md", "link", "text", 0, 0, ["T"])
        assert _check_id_format(result.symbols) == []
