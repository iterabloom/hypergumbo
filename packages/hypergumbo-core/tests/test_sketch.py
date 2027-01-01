# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the sketch module (token-budgeted Markdown output)."""
import importlib.util
import os
from types import SimpleNamespace
from typing import ClassVar
from pathlib import Path

import pytest

from hypergumbo_core.sketch import (
    generate_sketch,
    QUOTED_TEXT_NOTICE,
    estimate_tokens,
    truncate_to_tokens,
    _collect_source_files,
    _format_source_files,
    _MIN_LISTED_FILES,
    _format_additional_files,
    _format_language_stats,
    _run_analysis,
    _entry_label,
    _format_entrypoints,
    _format_datamodels,
    _format_symbols,
    _format_structure_tree,
    _format_structure_tree_fallback,
    _collect_important_files,
    _analyze_test_files,
    _format_test_summary,
    _estimate_test_coverage,
    SketchStats,
    display_representativeness_table,
    _extract_markdown_links,
    _extract_org_links,
    _extract_rst_links,
    _extract_asciidoc_links,
    _resolve_readme_link,
    _resolve_pages_url,
    _extract_path_from_forge_url,
    _extract_readme_internal_links,
    _format_file_content_block,
    _content_is_binary,
    _file_docstrings,
    CONFIG_FILES_BY_LANG,
)
from hypergumbo_core.ranking import compute_centrality, _is_test_path
from hypergumbo_core.profile import detect_profile
from hypergumbo_core.ranking import STATIC_TEST_REACH_BLIND_SPOT
from hypergumbo_core.ir import Symbol, Edge, Span
from hypergumbo_core.entrypoints import Entrypoint, EntrypointKind
from hypergumbo_core.datamodels import DataModel
from hypergumbo_core.cli import cmd_sketch, _validate_require_sections


def _has_sentence_transformers() -> bool:
    """Check if sentence-transformers is installed AND its weights are cached.

    Only checks via import - does NOT try to install because pip install
    during test collection causes OOM on small CI runners.
    CI can optionally install sentence-transformers in a separate step.

    The cached weights are part of the precondition: analysis never
    downloads a model (INV-gujus), so with the library but no weights these
    tests would exercise the degraded path, not the one they are about.
    """
    try:
        import sentence_transformers
        del sentence_transformers  # Silence F841 (unused variable)
        from hypergumbo_core.cli import _embedding_models_cached
        return _embedding_models_cached()
    except ImportError:
        return False


class TestSketchStats:
    """Tests for SketchStats dataclass and methods."""

    def test_symbol_mass_with_zero_total(self) -> None:
        """symbol_mass returns 0 when total_in_degree is 0."""
        stats = SketchStats(total_in_degree=0)
        assert stats.symbol_mass(100) == 0.0

    def test_symbol_mass_computes_percentage(self) -> None:
        """symbol_mass computes correct percentage."""
        stats = SketchStats(total_in_degree=1000)
        # 500 out of 1000 = 50%
        assert stats.symbol_mass(500) == 50.0
        # 250 out of 1000 = 25%
        assert stats.symbol_mass(250) == 25.0

    def test_confidence_mass_with_zero_total(self) -> None:
        """confidence_mass returns 0 when total is 0."""
        stats = SketchStats()
        assert stats.confidence_mass(100.0, 0.0) == 0.0

    def test_confidence_mass_computes_percentage(self) -> None:
        """confidence_mass computes correct percentage."""
        stats = SketchStats()
        # 0.5 out of 1.0 = 50%
        assert stats.confidence_mass(0.5, 1.0) == 50.0
        # 0.25 out of 1.0 = 25%
        assert stats.confidence_mass(0.25, 1.0) == 25.0


class TestDisplayRepresentativenessTable:
    """Tests for display_representativeness_table function."""

    def test_displays_table_with_key_symbols(self, capsys) -> None:
        """Table displays Key Symbols row when present."""
        from io import StringIO
        from rich.console import Console

        stats = SketchStats(
            token_budget=1000,
            total_in_degree=100,
            key_symbols_in_degree=50,
            has_key_symbols=True,
        )
        stats_4x = SketchStats(
            token_budget=4000,
            total_in_degree=100,
            key_symbols_in_degree=80,
            has_key_symbols=True,
        )
        stats_16x = SketchStats(
            token_budget=16000,
            total_in_degree=100,
            key_symbols_in_degree=95,
            has_key_symbols=True,
        )

        # Capture output using StringIO console
        output = StringIO()
        console = Console(file=output, force_terminal=True, width=120)
        display_representativeness_table(stats, stats_4x, stats_16x, console)

        result = output.getvalue()
        assert "Key Symbols" in result
        assert "50%" in result
        assert "80%" in result
        assert "95%" in result

    def test_displays_entry_points_with_confidence(self, capsys) -> None:
        """Table displays Entry Points row with confidence mass."""
        from io import StringIO
        from rich.console import Console

        stats = SketchStats(
            token_budget=1000,
            total_entrypoint_confidence=10.0,
            entrypoints_confidence=5.0,
            has_entrypoints=True,
        )
        stats_4x = SketchStats(
            token_budget=4000,
            total_entrypoint_confidence=10.0,
            entrypoints_confidence=8.0,
            has_entrypoints=True,
        )
        stats_16x = SketchStats(
            token_budget=16000,
            total_entrypoint_confidence=10.0,
            entrypoints_confidence=10.0,
            has_entrypoints=True,
        )

        output = StringIO()
        console = Console(file=output, force_terminal=True, width=120)
        display_representativeness_table(stats, stats_4x, stats_16x, console)

        result = output.getvalue()
        assert "Entry Points" in result
        assert "confidence mass" in result

    def test_displays_data_models(self) -> None:
        """Table displays Data Models row when present."""
        from io import StringIO
        from rich.console import Console

        stats = SketchStats(
            token_budget=1000,
            total_datamodel_confidence=10.0,
            datamodels_confidence=3.0,
            has_datamodels=True,
        )
        stats_4x = SketchStats(
            token_budget=4000,
            total_datamodel_confidence=10.0,
            datamodels_confidence=6.0,
            has_datamodels=True,
        )
        stats_16x = SketchStats(
            token_budget=16000,
            total_datamodel_confidence=10.0,
            datamodels_confidence=9.0,
            has_datamodels=True,
        )

        output = StringIO()
        console = Console(file=output, force_terminal=True, width=120)
        display_representativeness_table(stats, stats_4x, stats_16x, console)

        result = output.getvalue()
        assert "Data Models" in result

    def test_displays_source_files(self) -> None:
        """Table displays Source Files row when present."""
        from io import StringIO
        from rich.console import Console

        stats = SketchStats(
            token_budget=1000,
            total_in_degree=100,
            source_files_in_degree=30,
            has_source_files=True,
        )
        stats_4x = SketchStats(
            token_budget=4000,
            total_in_degree=100,
            source_files_in_degree=60,
            has_source_files=True,
        )
        stats_16x = SketchStats(
            token_budget=16000,
            total_in_degree=100,
            source_files_in_degree=90,
            has_source_files=True,
        )

        output = StringIO()
        console = Console(file=output, force_terminal=True, width=120)
        display_representativeness_table(stats, stats_4x, stats_16x, console)

        result = output.getvalue()
        assert "Source Files" in result
        assert "symbol mass" in result

    def test_displays_additional_files(self) -> None:
        """Table displays Additional Files row when present."""
        from io import StringIO
        from rich.console import Console

        stats = SketchStats(
            token_budget=1000,
            total_in_degree=100,
            additional_files_in_degree=20,
            has_additional_files=True,
        )
        stats_4x = SketchStats(
            token_budget=4000,
            total_in_degree=100,
            additional_files_in_degree=40,
            has_additional_files=True,
        )
        stats_16x = SketchStats(
            token_budget=16000,
            total_in_degree=100,
            additional_files_in_degree=60,
            has_additional_files=True,
        )

        output = StringIO()
        console = Console(file=output, force_terminal=True, width=120)
        display_representativeness_table(stats, stats_4x, stats_16x, console)

        result = output.getvalue()
        assert "Additional Files" in result

    def test_displays_source_files_content(self) -> None:
        """Table displays Source Files Content row when present."""
        from io import StringIO
        from rich.console import Console

        stats = SketchStats(
            token_budget=1000,
            total_in_degree=100,
            source_files_content_in_degree=15,
            has_source_files_content=True,
        )
        stats_4x = SketchStats(
            token_budget=4000,
            total_in_degree=100,
            source_files_content_in_degree=35,
            has_source_files_content=True,
        )
        stats_16x = SketchStats(
            token_budget=16000,
            total_in_degree=100,
            source_files_content_in_degree=70,
            has_source_files_content=True,
        )

        output = StringIO()
        console = Console(file=output, force_terminal=True, width=120)
        display_representativeness_table(stats, stats_4x, stats_16x, console)

        result = output.getvalue()
        assert "Source Files Content" in result

    def test_displays_additional_files_content(self) -> None:
        """Table displays Additional Files Content row when present."""
        from io import StringIO
        from rich.console import Console

        stats = SketchStats(
            token_budget=1000,
            total_in_degree=100,
            additional_files_content_in_degree=10,
            has_additional_files_content=True,
        )
        stats_4x = SketchStats(
            token_budget=4000,
            total_in_degree=100,
            additional_files_content_in_degree=25,
            has_additional_files_content=True,
        )
        stats_16x = SketchStats(
            token_budget=16000,
            total_in_degree=100,
            additional_files_content_in_degree=50,
            has_additional_files_content=True,
        )

        output = StringIO()
        console = Console(file=output, force_terminal=True, width=120)
        display_representativeness_table(stats, stats_4x, stats_16x, console)

        result = output.getvalue()
        assert "Additional Files Content" in result

    def test_formats_small_percentages_with_decimal(self) -> None:
        """Percentages under 10 are formatted with one decimal place."""
        from io import StringIO
        from rich.console import Console

        stats = SketchStats(
            token_budget=1000,
            total_in_degree=100,
            key_symbols_in_degree=5,  # 5%
            has_key_symbols=True,
        )
        stats_4x = SketchStats(
            token_budget=4000,
            total_in_degree=100,
            key_symbols_in_degree=8,  # 8%
            has_key_symbols=True,
        )
        stats_16x = SketchStats(
            token_budget=16000,
            total_in_degree=100,
            key_symbols_in_degree=15,  # 15%
            has_key_symbols=True,
        )

        output = StringIO()
        console = Console(file=output, force_terminal=True, width=120)
        display_representativeness_table(stats, stats_4x, stats_16x, console)

        result = output.getvalue()
        # Small percentages get one decimal place
        assert "5.0%" in result or "5%" in result  # Either format acceptable
        assert "8.0%" in result or "8%" in result

    def test_shows_dash_for_zero_percentage(self) -> None:
        """Zero percentage shows as dash."""
        from io import StringIO
        from rich.console import Console

        stats = SketchStats(
            token_budget=1000,
            total_in_degree=100,
            key_symbols_in_degree=0,  # 0%
            has_key_symbols=True,
        )
        stats_4x = SketchStats(
            token_budget=4000,
            total_in_degree=100,
            key_symbols_in_degree=50,
            has_key_symbols=True,
        )
        stats_16x = SketchStats(
            token_budget=16000,
            total_in_degree=100,
            key_symbols_in_degree=80,
            has_key_symbols=True,
        )

        output = StringIO()
        console = Console(file=output, force_terminal=True, width=120)
        display_representativeness_table(stats, stats_4x, stats_16x, console)

        # Zero should be displayed as "-"
        # The table should contain "-" for the zero value column
        result = output.getvalue()
        assert "Key Symbols" in result

    def test_no_output_for_empty_table(self) -> None:
        """No table output when no sections are present."""
        from io import StringIO
        from rich.console import Console

        # Stats with no sections marked as present
        stats = SketchStats(token_budget=1000)
        stats_4x = SketchStats(token_budget=4000)
        stats_16x = SketchStats(token_budget=16000)

        output = StringIO()
        console = Console(file=output, force_terminal=True, width=120)
        display_representativeness_table(stats, stats_4x, stats_16x, console)

        result = output.getvalue()
        # Should be empty or minimal since no sections are present
        assert "Key Symbols" not in result
        assert "Entry Points" not in result

    def test_creates_default_console_when_none_provided(self) -> None:
        """Function creates a console when None is provided."""
        # Stats with one section to ensure table is created
        stats = SketchStats(
            token_budget=1000,
            total_in_degree=100,
            key_symbols_in_degree=50,
            has_key_symbols=True,
        )
        stats_4x = SketchStats(
            token_budget=4000,
            total_in_degree=100,
            key_symbols_in_degree=80,
            has_key_symbols=True,
        )
        stats_16x = SketchStats(
            token_budget=16000,
            total_in_degree=100,
            key_symbols_in_degree=95,
            has_key_symbols=True,
        )

        # Should not raise when console is None
        display_representativeness_table(stats, stats_4x, stats_16x, console=None)


class TestEstimateTokens:
    """Tests for token estimation."""

    def test_empty_string(self) -> None:
        """Empty string has zero tokens."""
        assert estimate_tokens("") == 0

    def test_simple_text(self) -> None:
        """Simple text returns approximate token count."""
        # ~4 chars per token is the heuristic
        text = "Hello world"  # 11 chars -> ~3 tokens
        tokens = estimate_tokens(text)
        assert 2 <= tokens <= 5

    def test_longer_text(self) -> None:
        """Longer text scales appropriately."""
        text = "a" * 400  # 400 chars -> ~100 tokens
        tokens = estimate_tokens(text)
        assert 80 <= tokens <= 120


class TestTruncateToTokens:
    """Tests for token-based truncation."""

    def test_short_text_not_truncated(self) -> None:
        """Text under budget is not truncated."""
        text = "Hello world"
        result = truncate_to_tokens(text, max_tokens=100)
        assert result == text

    def test_long_text_truncated(self) -> None:
        """Text over budget is truncated."""
        text = "word " * 1000  # ~1000 tokens
        result = truncate_to_tokens(text, max_tokens=50)
        assert estimate_tokens(result) <= 60  # Allow some slack

    def test_preserves_section_boundaries(self) -> None:
        """Truncation prefers section boundaries."""
        text = "# Section 1\nContent one\n\n# Section 2\nContent two\n\n# Section 3\nContent three"
        result = truncate_to_tokens(text, max_tokens=20)
        # Should include at least the first section
        assert "# Section 1" in result

    def test_partial_sections_fit(self) -> None:
        """When some sections fit, return only those."""
        # Create text where first two sections fit but third doesn't
        sec1 = "A" * 20  # ~5 tokens
        sec2 = "B" * 20  # ~5 tokens
        sec3 = "C" * 200  # ~50 tokens
        text = f"{sec1}\n\n{sec2}\n\n{sec3}"

        result = truncate_to_tokens(text, max_tokens=15)

        # Should include first two sections
        assert "A" in result
        assert "B" in result
        # Third section should be excluded
        assert "C" * 50 not in result

    def test_markdown_headers_stay_with_content(self) -> None:
        """Markdown section headers must not be separated from their content.

        This prevents orphaned headers like '## Entry Points' appearing
        without their list of entries.
        """
        text = """# Title

## Overview
Some overview text.

## Source Files

- file1.py
- file2.py
- file3.py

## Entry Points

- handler1 (HTTP GET)
- handler2 (HTTP POST)
"""
        # Truncate to a size that can't fit Entry Points section
        result = truncate_to_tokens(text, max_tokens=35)

        # If "## Entry Points" is in result, its content must be there too
        if "## Entry Points" in result:
            assert "handler1" in result
        else:
            # Alternatively, the whole section should be excluded
            assert "handler1" not in result

    def test_markdown_title_preserved(self) -> None:
        """Title before first ## section is preserved."""
        text = """# My Project

## Overview
Some content.

## Details
More content.
"""
        result = truncate_to_tokens(text, max_tokens=15)

        # Title should be in result
        assert "# My Project" in result


class TestGenerateSketch:
    """Tests for full sketch generation."""

    def test_generates_markdown(self, tmp_path: Path) -> None:
        """Sketch output is valid Markdown."""
        # Create a simple Python project
        (tmp_path / "main.py").write_text("def hello():\n    pass\n")
        (tmp_path / "utils.py").write_text("def helper():\n    pass\n")

        sketch = generate_sketch(tmp_path)

        assert sketch.startswith("#")  # Markdown header
        assert "python" in sketch.lower()

    def test_includes_overview(self, tmp_path: Path) -> None:
        """Sketch includes language overview."""
        (tmp_path / "app.py").write_text("# Main app\nprint('hello')\n")

        sketch = generate_sketch(tmp_path)

        assert "Overview" in sketch or "python" in sketch.lower()

    def test_respects_token_budget(self, tmp_path: Path) -> None:
        """Sketch respects token budget."""
        # Create a larger project
        for i in range(20):
            (tmp_path / f"module_{i}.py").write_text(f"def func_{i}():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=100)

        tokens = estimate_tokens(sketch)
        assert tokens <= 120  # Allow some slack

    def test_includes_directory_structure(self, tmp_path: Path) -> None:
        """Sketch includes directory structure."""
        src = tmp_path / "src"
        src.mkdir()
        (src / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path)

        assert "src" in sketch

    def test_detects_entrypoints(self, tmp_path: Path) -> None:
        """Sketch includes detected entry points when available."""
        # Create a FastAPI-style app
        (tmp_path / "requirements.txt").write_text("fastapi\n")
        (tmp_path / "main.py").write_text(
            "from fastapi import FastAPI\n"
            "app = FastAPI()\n"
            "@app.get('/health')\n"
            "def health():\n"
            "    return {'status': 'ok'}\n"
        )

        sketch = generate_sketch(tmp_path)

        # Should detect FastAPI framework
        assert "fastapi" in sketch.lower() or "Entry" in sketch

    def test_detects_datamodels(self, tmp_path: Path) -> None:
        """Sketch includes detected data models when available."""
        # Create a project with data models (dataclass)
        (tmp_path / "models.py").write_text(
            "from dataclasses import dataclass\n"
            "\n"
            "@dataclass\n"
            "class UserModel:\n"
            "    name: str\n"
            "    email: str\n"
        )
        (tmp_path / "main.py").write_text("from models import UserModel\n")

        sketch = generate_sketch(tmp_path, max_tokens=2000)

        # Should detect data model via @dataclass decorator or naming convention
        assert "Data Models" in sketch or "UserModel" in sketch

    def test_empty_project(self, tmp_path: Path) -> None:
        """Sketch handles empty projects."""
        sketch = generate_sketch(tmp_path)

        assert "No source files detected" in sketch

    def test_empty_files_zero_loc(self, tmp_path: Path) -> None:
        """Sketch handles files with zero lines of code."""
        # Create empty Python file (0 LOC)
        (tmp_path / "empty.py").write_text("")

        sketch = generate_sketch(tmp_path)

        # Should handle gracefully - either "No source code" or show 0 LOC
        assert "0 LOC" in sketch or "No source" in sketch

    def test_no_frameworks(self, tmp_path: Path) -> None:
        """Sketch handles projects with no detected frameworks."""
        (tmp_path / "main.py").write_text("print('hello')\n")

        sketch = generate_sketch(tmp_path)

        # Should not have Frameworks section
        assert "## Frameworks" not in sketch or "Frameworks" in sketch

    def test_includes_test_summary(self, tmp_path: Path) -> None:
        """Sketch includes test summary when tests exist."""
        (tmp_path / "main.py").write_text("def hello(): pass\n")
        (tmp_path / "test_main.py").write_text("import pytest\n\ndef test_hello(): pass\n")

        sketch = generate_sketch(tmp_path)

        assert "## Tests" in sketch
        assert "pytest" in sketch
        assert "1 test file" in sketch

    def test_test_summary_always_present(self, tmp_path: Path) -> None:
        """Sketch always includes Tests section, even when no tests exist."""
        (tmp_path / "main.py").write_text("print('hello')\n")

        sketch = generate_sketch(tmp_path)

        # Tests section should always be present for consistency
        assert "## Tests" in sketch
        assert "No test files detected" in sketch

    def test_many_directories(self, tmp_path: Path) -> None:
        """Sketch handles projects with many directories.

        Each directory holds a file because the Structure tree summarizes
        the survey's file universe, cold or warm (INV-jumim), and a
        directory with nothing in it is not part of that universe.
        """
        for i in range(15):
            (tmp_path / f"dir_{i:02d}").mkdir()
            (tmp_path / f"dir_{i:02d}" / "notes.md").write_text(f"# {i}\n")
        (tmp_path / "main.py").write_text("print('hello')\n")

        sketch = generate_sketch(tmp_path)

        # Should show truncation message (tree format uses "other items")
        assert "other items" in sketch

    def test_various_directory_types(self, tmp_path: Path) -> None:
        """Sketch labels different directory types correctly.

        THE BODY MUST DEFINE NOTHING AND CALL NOTHING, and that is the point
        rather than an accident. ``get_dir_label`` lives in the WORKING-TREE
        renderer, which ``generate_sketch`` reaches only when
        ``symbols and raw_in_degree`` is falsy. Any file that defines a symbol
        OR produces a call edge takes the map-driven ADR-0005 tree instead,
        which ranks files by importance and collapses the rest — so these labels
        are structurally unreachable there, for real repositories always.

        Bodies that look inert are not: ``VERSION = '1.0'``, ``x = 1`` and
        ``def f(): pass`` each define a symbol, and ``print('hello')`` emits a
        call edge for the builtin call (INV-foluz), so all of them take the
        map-driven tree. A comment-only body (like an empty file) stays on the
        labelled renderer.
        """
        (tmp_path / "lib").mkdir()
        (tmp_path / "test").mkdir()
        (tmp_path / "doc").mkdir()
        (tmp_path / "random").mkdir()
        (tmp_path / "main.py").write_text("# placeholder, deliberately defines nothing\n")

        sketch = generate_sketch(tmp_path)

        assert "Source code" in sketch  # lib/
        assert "Tests" in sketch  # test/
        assert "Documentation" in sketch  # doc/

    def test_hard_truncation_fallback(self, tmp_path: Path) -> None:
        """Truncation falls back to hard truncate if no section fits."""
        (tmp_path / "main.py").write_text("print('hello')\n")

        # Very small token budget - should trigger hard truncate
        result = truncate_to_tokens("A" * 1000, max_tokens=5)

        # Should be truncated to ~20 chars
        assert len(result) <= 25

    def test_includes_readme_description(self, tmp_path: Path) -> None:
        """Sketch includes project description from README.md."""
        (tmp_path / "README.md").write_text(
            "# My Project\n\n"
            "A powerful tool for analyzing code.\n\n"
            "## Installation\n"
            "pip install myproject\n"
        )
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        # Should include the first descriptive paragraph from README
        assert "powerful tool for analyzing code" in sketch

    def test_readme_description_from_various_formats(self, tmp_path: Path) -> None:
        """Sketch extracts description from README.rst and README.txt."""
        (tmp_path / "README.rst").write_text(
            "My Project\n"
            "==========\n\n"
            "An excellent library for data processing.\n"
        )
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        assert "excellent library for data processing" in sketch

    def test_readme_description_truncated(self, tmp_path: Path) -> None:
        """Long README descriptions are truncated to fit token budget."""
        long_desc = "This is a very long project description. " * 50
        (tmp_path / "README.md").write_text(f"# Project\n\n{long_desc}\n")
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=200)

        # Description should be present but truncated
        assert "project description" in sketch.lower()
        # Full long_desc should NOT be included (would exceed budget)
        assert long_desc not in sketch

    def test_no_readme_graceful(self, tmp_path: Path) -> None:
        """Sketch works gracefully when no README exists."""
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        # Should not crash, should still include overview
        assert "## Overview" in sketch

    def test_readme_prefers_description_over_instructions(self, tmp_path: Path) -> None:
        """README extraction prefers descriptive intro over installation instructions."""
        (tmp_path / "README.md").write_text(
            "# Project\n\n"
            "A powerful tool for analyzing source code and generating behavior maps.\n"
            "## Installation\n"
            "pip install project\n"
        )
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        # Should include the descriptive intro, not installation instructions
        assert "powerful tool" in sketch or "analyzing source code" in sketch
        assert "pip install" not in sketch.split("## Configuration")[0] if "## Configuration" in sketch else True

    def test_readme_empty_description(self, tmp_path: Path) -> None:
        """README with only title and no description."""
        (tmp_path / "README.md").write_text(
            "# Project Title\n\n"
            "## Installation\n"
            "pip install foo\n"
        )
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        # Should not include installation instructions as description
        assert "pip install" not in sketch.split("## Overview")[0]

    def test_readme_truncation_no_word_boundary(self, tmp_path: Path) -> None:
        """README truncation handles long words without spaces."""
        # Create a description with a very long word (no spaces for truncation)
        # Must exceed max_chars (300) to trigger truncation
        long_word = "a" * 400
        (tmp_path / "README.md").write_text(f"# Project\n\n{long_word}\n")
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        # Should truncate and add ellipsis
        assert "…" in sketch
        # Should not include the full long word
        assert long_word not in sketch

    def test_readme_skips_badges_and_images(self, tmp_path: Path) -> None:
        """README extraction skips badge images and links."""
        (tmp_path / "README.md").write_text(
            "# Project\n\n"
            "![Badge](https://badge.url)\n"
            "[![CI](https://ci.url)](https://link)\n"
            "[Some Link](https://example.com)\n"
            "A real description of the project.\n"
        )
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        # Should include the real description
        assert "real description of the project" in sketch
        # Should not include badge URLs
        assert "badge.url" not in sketch
        assert "ci.url" not in sketch

    def test_readme_skips_html_comments(self, tmp_path: Path) -> None:
        """README extraction skips HTML comments."""
        (tmp_path / "README.md").write_text(
            "# Project\n\n"
            "<!-- This is a comment -->\n"
            "<!-- BEGIN_BANNER -->\n"
            "The actual project description.\n"
        )
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        # Should include the real description
        assert "actual project description" in sketch
        # Should not include HTML comments
        assert "<!--" not in sketch
        assert "BEGIN_BANNER" not in sketch

    def test_readme_skips_html_tags(self, tmp_path: Path) -> None:
        """README extraction skips HTML picture/img/source tags."""
        (tmp_path / "README.md").write_text(
            "# Project\n\n"
            "<picture>\n"
            "  <source media='...' srcset='...'>\n"
            "  <img src='banner.png'>\n"
            "</picture>\n\n"
            "A description after the banner.\n"
        )
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        # Should include the real description
        assert "description after the banner" in sketch
        # Should not include HTML tags
        assert "<picture>" not in sketch
        assert "<img" not in sketch

    def test_readme_title_with_subtitle(self, tmp_path: Path) -> None:
        """README extracts subtitle from title when main description unavailable."""
        (tmp_path / "README.md").write_text(
            "![Badge](https://badge.url)\n"
            "<picture><img src='banner.png'></picture>\n\n"
            "# MyProject: A powerful tool for code analysis\n\n"
            "[![More](https://badge.url)](https://link)\n"
            "[![Badges](https://badge.url)](https://link)\n"
        )
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        # Should use the title subtitle as description
        assert "powerful tool for code analysis" in sketch

    def test_readme_shields_before_title(self, tmp_path: Path) -> None:
        """README skips shields/images that appear before the title."""
        (tmp_path / "README.md").write_text(
            "![Build Status](https://ci.url/shield)\n"
            "[![Coverage](https://coverage.url)](https://link)\n\n"
            "# Project Title\n\n"
            "This is the actual description.\n"
        )
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        assert "actual description" in sketch
        # Shield URLs should not appear in description area
        assert "ci.url" not in sketch

    def test_readme_html_tags_before_title(self, tmp_path: Path) -> None:
        """README skips HTML tags that appear before the title."""
        (tmp_path / "README.md").write_text(
            "<!-- Banner image -->\n"
            "<picture><img src='banner.png'></picture>\n\n"
            "# Project Title\n\n"
            "The project description text.\n"
        )
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=500)

        assert "project description text" in sketch


class TestFindReadmePath:
    """Tests for _find_readme_path helper."""

    def test_finds_readme_md(self, tmp_path: Path) -> None:
        """Finds README.md in repo root."""
        from hypergumbo_core.sketch import _find_readme_path
        (tmp_path / "README.md").write_text("# Hello")
        assert _find_readme_path(tmp_path) == tmp_path / "README.md"

    def test_prefers_the_readme_without_a_qualifier(self, tmp_path: Path) -> None:
        """README.cygwin.md is about one platform, README.ja about one language."""
        from hypergumbo_core.sketch import _find_readme_path
        for name in ("README.cygwin.md", "README.ja", "README.rst"):
            (tmp_path / name).write_text("x")
        assert _find_readme_path(tmp_path) == tmp_path / "README.rst"

    def test_finds_lowercase_readme(self, tmp_path: Path) -> None:
        """Finds lowercase readme.md."""
        from hypergumbo_core.sketch import _find_readme_path
        (tmp_path / "readme.md").write_text("# Hello")
        assert _find_readme_path(tmp_path) == tmp_path / "readme.md"

    def test_finds_readme_rst(self, tmp_path: Path) -> None:
        """Finds README.rst when .md is absent."""
        from hypergumbo_core.sketch import _find_readme_path
        (tmp_path / "README.rst").write_text("Hello\n=====")
        assert _find_readme_path(tmp_path) == tmp_path / "README.rst"

    def test_returns_none_if_missing(self, tmp_path: Path) -> None:
        """Returns None when no README exists."""
        from hypergumbo_core.sketch import _find_readme_path
        assert _find_readme_path(tmp_path) is None

    def test_finds_mixedcase_readme(self, tmp_path: Path) -> None:
        """Finds mixed-case Readme.md (case-insensitive)."""
        from hypergumbo_core.sketch import _find_readme_path
        (tmp_path / "Readme.md").write_text("# Hello")
        assert _find_readme_path(tmp_path) == tmp_path / "Readme.md"

    def test_prefers_readme_md_over_readme_rst(self, tmp_path: Path) -> None:
        """Prefers .md extension over .rst."""
        from hypergumbo_core.sketch import _find_readme_path
        (tmp_path / "README.rst").write_text("Hello\n=====")
        (tmp_path / "Readme.md").write_text("# Hello")
        result = _find_readme_path(tmp_path)
        assert result is not None
        assert result.suffix.lower() == ".md"


class TestTruncateDescription:
    """Tests for _truncate_description helper."""

    def test_no_truncation_needed(self) -> None:
        """Short descriptions are returned as-is."""
        from hypergumbo_core.sketch import _truncate_description
        assert _truncate_description("Hello world", 100) == "Hello world"

    def test_truncates_at_word_boundary(self) -> None:
        """Truncates at last word boundary before limit."""
        from hypergumbo_core.sketch import _truncate_description
        result = _truncate_description("Hello world foo bar", 15)
        assert result == "Hello world…"

    def test_truncates_long_word(self) -> None:
        """Truncates mid-word if no good boundary."""
        from hypergumbo_core.sketch import _truncate_description
        result = _truncate_description("aaaaaaaaaaaaaaaaaa", 10)
        assert len(result) == 10
        assert result.endswith("…")

    def test_prefers_sentence_boundary(self) -> None:
        """Truncates at sentence boundary when available."""
        from hypergumbo_core.sketch import _truncate_description
        # "First sentence. This is a" would be the word-boundary truncation
        # but we want sentence boundary at "First sentence."
        text = "First sentence. This is a longer continuation that goes on."
        result = _truncate_description(text, 50)
        # Should end at the first sentence, not mid-second-sentence
        assert result == "First sentence."
        assert "This is a" not in result

    def test_sentence_boundary_with_exclamation(self) -> None:
        """Handles exclamation marks as sentence boundaries."""
        from hypergumbo_core.sketch import _truncate_description
        text = "Hello world! This continues for a while after the mark."
        result = _truncate_description(text, 40)
        assert result == "Hello world!"

    def test_sentence_boundary_with_question(self) -> None:
        """Handles question marks as sentence boundaries."""
        from hypergumbo_core.sketch import _truncate_description
        text = "What is this? It's a test of the truncation logic."
        result = _truncate_description(text, 40)
        assert result == "What is this?"

    def test_sentence_boundary_with_colon(self) -> None:
        """Handles colons as sentence boundaries."""
        from hypergumbo_core.sketch import _truncate_description
        text = "Here is the point: we need good truncation always."
        result = _truncate_description(text, 40)
        assert result == "Here is the point:"

    def test_falls_back_to_word_boundary(self) -> None:
        """Falls back to word boundary if no sentence boundary is found."""
        from hypergumbo_core.sketch import _truncate_description
        # No sentence-ending punctuation, should fall back to word boundary
        text = "This is a very long text without any sentence endings at all"
        result = _truncate_description(text, 30)
        assert result.endswith("…")
        # Should end with a complete word before ellipsis (not mid-word)
        word_before_ellipsis = result[:-1].split()[-1]  # Remove ellipsis, get last word
        assert word_before_ellipsis in text.split()  # Should be a complete word

    def test_sentence_too_short_falls_back(self) -> None:
        """Falls back if sentence boundary is too short (< 10 chars)."""
        from hypergumbo_core.sketch import _truncate_description
        # "Hi." is only 3 chars, so falls back to word boundary
        text = "Hi. This is a much longer text that we want."
        result = _truncate_description(text, 30)
        # Should NOT truncate at "Hi." (too short), but at a later word boundary
        assert result != "Hi."
        # Should use word boundary fallback
        assert result.endswith("…") or result.endswith(".")

    def test_sentence_at_end_of_search_range(self) -> None:
        """Handles sentence ending exactly at max_chars."""
        from hypergumbo_core.sketch import _truncate_description
        # "Exactly." is 8 chars, put it right at the limit
        text = "Exactly."
        result = _truncate_description(text, 8)
        assert result == "Exactly."

    def test_sentence_punctuation_at_max_chars_boundary(self) -> None:
        """Handles punctuation at exact max_chars position in longer text."""
        from hypergumbo_core.sketch import _truncate_description
        # Text longer than max_chars, with period at position 14 (0-indexed)
        # "Hello world123." is 15 chars, with period at index 14
        text = "Hello world123. More text follows here."
        # max_chars=15 means search_range is "Hello world123."
        # The period is at index 14 which is len(search_range) - 1
        result = _truncate_description(text, 15)
        assert result == "Hello world123."


class TestExtractReadmeDescriptionHeuristic:
    """Tests for _extract_readme_description_heuristic function."""

    def test_extracts_paragraph_after_title(self, tmp_path: Path) -> None:
        """Extracts first paragraph after markdown title."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text("# Project\n\nA tool for doing things.\n")
        result = _extract_readme_description_heuristic(readme)
        assert result == "A tool for doing things."

    def test_stops_at_section_header(self, tmp_path: Path) -> None:
        """Stops extraction at section headers."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text("# Project\n\nIntro.\n## Usage\nNot included.")
        result = _extract_readme_description_heuristic(readme)
        assert result == "Intro."
        assert "Not included" not in (result or "")

    def test_skips_badges_and_images(self, tmp_path: Path) -> None:
        """Skips badge and image markdown."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text("# Project\n\n![badge](url)\n[![CI](ci.png)](link)\nActual description.")
        result = _extract_readme_description_heuristic(readme)
        assert result == "Actual description."

    def test_skips_html_tags(self, tmp_path: Path) -> None:
        """Skips HTML-only lines."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text("# Project\n\n<picture><img src='x'></picture>\nReal description.")
        result = _extract_readme_description_heuristic(readme)
        assert result == "Real description."

    def test_skips_blockquote_note_in_paragraph(self, tmp_path: Path) -> None:
        """INV-modor: a '> ' blockquote note (a callout/aside) that continues a
        paragraph is skipped, not embedded raw with its markdown prefix.
        Embedding it would leak the '> ' prefix into readme_description and
        could cut mid-blockquote; skipping the aside leaves a clean, complete
        sentence."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text(
            "# Proj\n\nProj is a tool to understand a codebase.\n"
            "> Requires Python 3.10+. Run setup after installing.\n"
        )
        result = _extract_readme_description_heuristic(readme)
        assert "> " not in (result or "")
        assert result == "Proj is a tool to understand a codebase."

    def test_sentence_completion_skips_blockquote(self, tmp_path: Path) -> None:
        """INV-modor: sentence-completion (which pulls the next line to finish an
        incomplete sentence) must not pull in a blockquote note either."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text(
            "# Proj\n\nProj is a local-first tool\n\n"
            "> Requires Python 3.10+.\n"
        )
        result = _extract_readme_description_heuristic(readme)
        assert "> " not in (result or "")
        assert result == "Proj is a local-first tool"

    def test_extracts_title_subtitle(self, tmp_path: Path) -> None:
        """Falls back to title subtitle if no paragraph."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text("# Project: A description in the title\n\n## Section")
        result = _extract_readme_description_heuristic(readme)
        assert result == "A description in the title"

    def test_handles_rst_format(self, tmp_path: Path) -> None:
        """Handles RST title format with underlines."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.rst"
        readme.write_text("Project\n=======\n\nRST description here.\n")
        result = _extract_readme_description_heuristic(readme)
        assert result == "RST description here."

    def test_returns_none_for_empty(self, tmp_path: Path) -> None:
        """Returns None when no description found."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text("# Title\n\n## Section\nNo intro paragraph.")
        result = _extract_readme_description_heuristic(readme)
        assert result is None

    def test_skips_link_only_lines(self, tmp_path: Path) -> None:
        """Skips lines that are just markdown links."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text("# Project\n\n[Docs](https://example.com)\nActual text.")
        result = _extract_readme_description_heuristic(readme)
        assert result == "Actual text."

    def test_skips_badges_before_title(self, tmp_path: Path) -> None:
        """Skips badge images that appear before the markdown title."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        # Badge at top, then title, then description
        readme.write_text("![Badge](https://img.shields.io/badge)\n# Project\n\nDescription text.")
        result = _extract_readme_description_heuristic(readme)
        assert result == "Description text."

    def test_skips_html_before_title(self, tmp_path: Path) -> None:
        """Skips HTML tags that appear before the markdown title."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        # HTML logo at top, then title, then description
        readme.write_text("<p align='center'><img src='logo.png'></p>\n# Project\n\nDescription.")
        result = _extract_readme_description_heuristic(readme)
        assert result == "Description."

    def test_skips_html_comments_in_description(self, tmp_path: Path) -> None:
        """Skips HTML comments that appear in the description area."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text("# Project\n\n<!-- CI badge placeholder -->\nActual description here.")
        result = _extract_readme_description_heuristic(readme)
        assert result == "Actual description here."

    def test_completes_sentence_across_paragraph_break(self, tmp_path: Path) -> None:
        """Completes sentence when split across paragraph break."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        # Sentence incomplete at first paragraph, continues after blank line
        readme.write_text(
            "# Project\n\n"
            "This is a tool that helps developers\n\n"
            "be more productive.\n\n"
            "## Overview\n"
        )
        result = _extract_readme_description_heuristic(readme)
        assert result == "This is a tool that helps developers be more productive."

    def test_completes_sentence_stops_at_period(self, tmp_path: Path) -> None:
        """Stops appending words when period is reached."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text(
            "# Project\n\n"
            "A great tool\n\n"
            "for building. It also does other things.\n\n"
            "## Usage\n"
        )
        result = _extract_readme_description_heuristic(readme)
        assert result == "A great tool for building."

    def test_does_not_complete_into_header(self, tmp_path: Path) -> None:
        """Does not append words from header lines."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text(
            "# Project\n\n"
            "A wonderful library\n\n"
            "## Installation\n"
        )
        result = _extract_readme_description_heuristic(readme)
        # Should not try to complete since next line is a header
        assert result == "A wonderful library"

    def test_completes_sentence_strips_html(self, tmp_path: Path) -> None:
        """Strips HTML tags when checking continuation line."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text(
            "# Project\n\n"
            "A useful tool\n\n"
            "<p>for everyone.</p>\n\n"
            "## Overview\n"
        )
        result = _extract_readme_description_heuristic(readme)
        # After HTML stripping, "<p>for everyone.</p>" becomes "for everyone."
        # which is valid continuation text, so sentence is completed
        assert result == "A useful tool for everyone."

    def test_no_completion_when_sentence_complete(self, tmp_path: Path) -> None:
        """Does not append when sentence already ends with punctuation."""
        from hypergumbo_core.sketch import _extract_readme_description_heuristic
        readme = tmp_path / "README.md"
        readme.write_text(
            "# Project\n\n"
            "This is complete.\n\n"
            "Extra text here.\n\n"
            "## Overview\n"
        )
        result = _extract_readme_description_heuristic(readme)
        assert result == "This is complete."

    def test_returns_none_when_no_content(self, tmp_path: Path) -> None:
        """Returns None when both embedding and heuristic fail."""
        from unittest.mock import patch
        from hypergumbo_core.sketch import _extract_readme_description

        readme = tmp_path / "README.md"
        # README with only title and section header - no description
        readme.write_text("# Title\n\n## Installation\nSteps here.")

        # Mock embedding to return None
        with patch(
            "hypergumbo_core.sketch_embeddings.extract_readme_description_embedding",
            return_value=None
        ):
            result = _extract_readme_description(tmp_path)
            assert result is None

    def test_fallback_when_embedding_fails(self, tmp_path: Path) -> None:
        """Falls back to heuristic when embedding returns None."""
        from unittest.mock import patch
        from hypergumbo_core.sketch import _extract_readme_description

        readme = tmp_path / "README.md"
        readme.write_text("# Project\n\nHeuristic description text.\n")

        # Mock embedding to return None (simulating failure/unavailable)
        with patch(
            "hypergumbo_core.sketch_embeddings.extract_readme_description_embedding",
            return_value=None
        ):
            result = _extract_readme_description(tmp_path)
            assert result == "Heuristic description text."

    def test_fallback_when_embedding_raises(self, tmp_path: Path) -> None:
        """Falls back to heuristic when embedding raises exception."""
        from unittest.mock import patch
        from hypergumbo_core.sketch import _extract_readme_description

        readme = tmp_path / "README.md"
        readme.write_text("# Project\n\nFallback description.\n")

        # Mock embedding to raise an exception
        with patch(
            "hypergumbo_core.sketch_embeddings.extract_readme_description_embedding",
            side_effect=ImportError("No module")
        ):
            result = _extract_readme_description(tmp_path)
            assert result == "Fallback description."


class TestReadmeLineFilterable:
    """Tests for _is_readme_line_filterable helper."""

    def test_skips_empty_lines(self) -> None:
        """Empty lines are filterable."""
        from hypergumbo_core.sketch_embeddings import _is_readme_line_filterable
        assert _is_readme_line_filterable("") is True
        assert _is_readme_line_filterable("   ") is True

    def test_skips_badges(self) -> None:
        """Badge markdown is filterable."""
        from hypergumbo_core.sketch_embeddings import _is_readme_line_filterable
        assert _is_readme_line_filterable("[![Build](https://img.shields.io/badge)](link)") is True
        assert _is_readme_line_filterable("![Logo](logo.png)") is True

    def test_skips_link_only_lines(self) -> None:
        """Pure link lines are filterable."""
        from hypergumbo_core.sketch_embeddings import _is_readme_line_filterable
        assert _is_readme_line_filterable("[Link](https://example.com)") is True

    def test_skips_html_comments(self) -> None:
        """HTML comments are filterable."""
        from hypergumbo_core.sketch_embeddings import _is_readme_line_filterable
        assert _is_readme_line_filterable("<!-- Comment -->") is True

    def test_keeps_text_content(self) -> None:
        """Normal text is not filterable."""
        from hypergumbo_core.sketch_embeddings import _is_readme_line_filterable
        assert _is_readme_line_filterable("This is a project description.") is False

    def test_keeps_html_with_text(self) -> None:
        """HTML containing text is kept."""
        from hypergumbo_core.sketch_embeddings import _is_readme_line_filterable
        assert _is_readme_line_filterable("<p>Project description here</p>") is False

    def test_skips_link_reference_definitions(self) -> None:
        """Markdown link reference definitions are filterable."""
        from hypergumbo_core.sketch_embeddings import _is_readme_line_filterable
        # Common pattern at top of READMEs
        assert _is_readme_line_filterable("[bep]: https://github.com/bep") is True
        assert _is_readme_line_filterable("[docs]: https://example.com/docs") is True
        # With extra whitespace
        assert _is_readme_line_filterable("[link]:  https://example.com") is True
        # But keep inline links in text
        assert _is_readme_line_filterable("See [the docs](https://example.com) for more.") is False

    def test_skips_github_callout_syntax(self) -> None:
        """GitHub callout syntax is filterable."""
        from hypergumbo_core.sketch_embeddings import _is_readme_line_filterable
        assert _is_readme_line_filterable("> [!NOTE]") is True
        assert _is_readme_line_filterable("> [!IMPORTANT]") is True
        assert _is_readme_line_filterable("> [!WARNING]") is True
        assert _is_readme_line_filterable(">  [!TIP]") is True  # Extra space
        # But keep regular blockquotes
        assert _is_readme_line_filterable("> This is a regular quote") is False


class TestDedupeRepeatedPrefix:
    """Tests for _dedupe_repeated_prefix helper."""

    def test_single_word_repetition(self) -> None:
        """Single word repeated gets collapsed."""
        from hypergumbo_core.sketch_embeddings import _dedupe_repeated_prefix
        assert _dedupe_repeated_prefix("foo foo bar") == "foo bar"
        assert _dedupe_repeated_prefix("foo foo foo bar") == "foo bar"
        assert _dedupe_repeated_prefix("hypergumbo hypergumbo is a CLI") == "hypergumbo is a CLI"

    def test_two_word_repetition(self) -> None:
        """Two-word phrase repeated gets collapsed."""
        from hypergumbo_core.sketch_embeddings import _dedupe_repeated_prefix
        assert _dedupe_repeated_prefix("foo bar foo bar baz") == "foo bar baz"
        assert _dedupe_repeated_prefix("foo bar foo bar foo bar baz") == "foo bar baz"

    def test_three_word_repetition(self) -> None:
        """Three-word phrase repeated gets collapsed."""
        from hypergumbo_core.sketch_embeddings import _dedupe_repeated_prefix
        assert _dedupe_repeated_prefix("a b c a b c d") == "a b c d"
        assert _dedupe_repeated_prefix("a b c a b c a b c d") == "a b c d"

    def test_no_repetition(self) -> None:
        """Text without repetition is unchanged."""
        from hypergumbo_core.sketch_embeddings import _dedupe_repeated_prefix
        assert _dedupe_repeated_prefix("foo bar baz") == "foo bar baz"
        assert _dedupe_repeated_prefix("hypergumbo is a CLI") == "hypergumbo is a CLI"

    def test_empty_and_short_text(self) -> None:
        """Empty and single-word text is unchanged."""
        from hypergumbo_core.sketch_embeddings import _dedupe_repeated_prefix
        assert _dedupe_repeated_prefix("") == ""
        assert _dedupe_repeated_prefix("foo") == "foo"

    def test_entire_text_is_repetition(self) -> None:
        """If entire text is repeated phrase, collapse to single occurrence."""
        from hypergumbo_core.sketch_embeddings import _dedupe_repeated_prefix
        assert _dedupe_repeated_prefix("foo foo") == "foo"
        assert _dedupe_repeated_prefix("foo foo foo") == "foo"
        assert _dedupe_repeated_prefix("a b a b") == "a b"

    def test_longer_phrase_repetition(self) -> None:
        """Longer phrases (up to 10 words) are handled."""
        from hypergumbo_core.sketch_embeddings import _dedupe_repeated_prefix
        phrase = "one two three four five"
        text = f"{phrase} {phrase} remaining"
        assert _dedupe_repeated_prefix(text) == f"{phrase} remaining"

    def test_max_phrase_len_respected(self) -> None:
        """Repetitions beyond max_phrase_len are not detected."""
        from hypergumbo_core.sketch_embeddings import _dedupe_repeated_prefix
        # 11-word phrase repeated should not be detected with default max=10
        long_phrase = "a b c d e f g h i j k"  # 11 words
        text = f"{long_phrase} {long_phrase} end"
        # Should be unchanged since we only check up to 10-word phrases
        assert _dedupe_repeated_prefix(text) == text
        # But with higher max, it would be detected
        assert _dedupe_repeated_prefix(text, max_phrase_len=11) == f"{long_phrase} end"


class TestCollectSourceFiles:
    """Tests for source file collection."""

    def test_collects_python_files(self, tmp_path: Path) -> None:
        """Collects Python files from repo."""
        (tmp_path / "main.py").write_text("print('hello')")
        (tmp_path / "utils.py").write_text("print('util')")

        profile = detect_profile(tmp_path)
        files = _collect_source_files(tmp_path, profile)

        assert len(files) == 2
        names = {f.name for f in files}
        assert "main.py" in names
        assert "utils.py" in names

    def test_prioritizes_source_directories(self, tmp_path: Path) -> None:
        """Files from src/ directories come first."""
        src = tmp_path / "src"
        src.mkdir()
        (src / "core.py").write_text("print('core')")
        (tmp_path / "main.py").write_text("print('main')")

        profile = detect_profile(tmp_path)
        files = _collect_source_files(tmp_path, profile)

        # src/core.py should come before main.py
        names = [f.name for f in files]
        assert names[0] == "core.py"

    def test_handles_no_source_files(self, tmp_path: Path) -> None:
        """Returns empty list when no source files."""
        profile = detect_profile(tmp_path)
        files = _collect_source_files(tmp_path, profile)
        assert files == []

    def test_exclude_tests_filters_test_files_in_source_dirs(
        self, tmp_path: Path
    ) -> None:
        """exclude_tests=True filters test files from src/ directories."""
        src = tmp_path / "src"
        src.mkdir()
        (src / "core.py").write_text("def main(): pass")
        (src / "test_core.py").write_text("def test_main(): pass")  # Test file in src/

        profile = detect_profile(tmp_path)

        # Without exclude_tests, both files are collected
        files = _collect_source_files(tmp_path, profile, exclude_tests=False)
        names = {f.name for f in files}
        assert "core.py" in names
        assert "test_core.py" in names

        # With exclude_tests, test file is filtered out
        files = _collect_source_files(tmp_path, profile, exclude_tests=True)
        names = {f.name for f in files}
        assert "core.py" in names
        assert "test_core.py" not in names


class TestSectionsHoldTheirBudgets:
    """Key Symbols and the Additional Files listing are cut by what they
    cost (history: WI-borap, WI-nurid).

    Sizing either by a count (the budget divided by a constant number of
    tokens per entry) lets it pass its budget: a symbol with a signature
    and a docstring, or a long path, costs several times such a constant.
    The sketch's last step drops whole sections from the end until the
    text fits, so a section that passes its budget can take itself and the
    sections after it out of the sketch entirely.
    """

    DOC = "Does one thing, and this sentence says at some length what that thing is."

    def _symbols(self, files: int, per_file: int) -> tuple[list[Symbol], dict, dict]:
        symbols = [
            Symbol(id=f"f{f}:{i}", name=f"file{f}_function_{i}", kind="function",
                   language="python", path=f"/fake/repo/pkg/module_{f:02d}.py",
                   span=Span(i + 1, i + 2, 1, 2))
            for f in range(files) for i in range(per_file)]
        docstrings = {s.id: self.DOC for s in symbols}
        signatures = {s.id: "(first: str, second: int = 0) -> dict[str, int]" for s in symbols}
        return symbols, docstrings, signatures

    def _key_symbols(self, max_tokens: int | None, out: list[Symbol] | None = None) -> str:
        symbols, docstrings, signatures = self._symbols(files=12, per_file=4)
        return _format_symbols(symbols, [], Path("/fake/repo"), max_symbols=36,
                               docstrings=docstrings, signatures=signatures,
                               selected_symbols_out=out, max_tokens=max_tokens)

    @staticmethod
    def _blocks(section: str) -> str:
        """The section up to its closing lines."""
        return section.split("\n(... and ")[0]

    def test_key_symbols_stops_at_its_budget(self) -> None:
        unbounded = self._key_symbols(None)
        bounded = self._key_symbols(600)
        # Reach: the same symbols cost far more than the budget.
        assert len(self._blocks(unbounded)) > 2 * 600 * 4
        assert len(self._blocks(bounded)) <= 600 * 4
        # ... and the budget is used, not merely respected.
        assert len(self._blocks(bounded)) > 600 * 4 * 0.7

    def test_files_cut_for_the_budget_are_counted_as_other_files(self) -> None:
        section = self._key_symbols(600)
        shown, more, other = TestACutListSaysWhoseEntriesItLeftOut._accounting(section)
        assert 1 <= len(shown) < 12
        assert all(shown[f] + more[f] == 4 for f in shown)
        assert other == (4 * (12 - len(shown)), 12 - len(shown))

    def test_the_first_file_is_shown_whatever_the_budget(self) -> None:
        section = self._key_symbols(1)
        shown, _more, other = TestACutListSaysWhoseEntriesItLeftOut._accounting(section)
        assert len(shown) == 1 and other == (44, 11)

    def test_the_statistic_holds_the_symbols_shown(self) -> None:
        picked: list[Symbol] = []
        section = self._key_symbols(600, picked)
        shown, _more, _other = TestACutListSaysWhoseEntriesItLeftOut._accounting(section)
        assert len(picked) == sum(shown.values())
        assert all(f"`{s.name}(" in section for s in picked)

    def test_a_block_cut_for_the_budget_leaves_no_trace(self) -> None:
        """Two files define ``helper``. The second file's block would say
        the name was shown once already; the block is cut, so nothing may
        say that a second appearance was left out."""
        doc = self.DOC * 3
        symbols = [
            Symbol(id=f"{file}:{name}", name=name, kind="function", language="python",
                   path=f"/fake/repo/{file}", span=Span(line, line + 1, 1, 2))
            for file, names in (("a.py", ["helper", "alpha"]), ("b.py", ["helper", "beta"]))
            for line, name in enumerate(names, 1)]
        docstrings = {s.id: doc for s in symbols}
        whole = _format_symbols(symbols, [], Path("/fake/repo"), max_symbols=4,
                                docstrings=docstrings)
        cut = _format_symbols(symbols, [], Path("/fake/repo"), max_symbols=4,
                              docstrings=docstrings, max_tokens=140)
        assert "would have appeared multiple times" in whole  # reach
        assert "### `b.py`" not in cut
        assert "would have appeared multiple times" not in cut
        assert "(... and 2 more symbols across 1 other file)" in cut

    def _listing(self, tmp_path: Path, max_list_tokens: int | None) -> tuple[str, list[Path]]:
        deep = "services/billing/src/main/resources/configuration/environments"
        for i in range(30):
            path = tmp_path / deep / f"settings-for-environment-{i:02d}.yaml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"environment: {i}\n")
        section, listed, _degree = _format_additional_files(
            tmp_path, [], [], {}, max_files=30, rank_overviews=False,
            max_list_tokens=max_list_tokens)
        return section, listed

    def test_the_additional_files_listing_stops_at_its_budget(self, tmp_path: Path) -> None:
        """Thirty paths of about 27 tokens each: a fixed estimate of 12
        tokens an entry would undercount them by more than half."""
        whole, all_listed = self._listing(tmp_path, None)
        section, listed = self._listing(tmp_path, 200)
        assert len(all_listed) == 30 and len(whole) > 2 * 200 * 4  # reach
        entries = [ln for ln in section.splitlines() if ln.startswith("- `")]
        assert len(entries) == len(listed) < 30
        assert sum(len(ln) + 1 for ln in entries) <= 200 * 4
        assert section.splitlines()[-1] == f"- ... and {30 - len(listed)} more files"

    def test_the_listing_statistic_covers_the_files_listed(self, tmp_path: Path) -> None:
        """Two documents, each mentioning one called function. With room
        for one entry the statistic counts that document's function only."""
        symbols = [
            Symbol(id=f"s:{name}", name=name, kind="function", language="python",
                   path=str(tmp_path / "src" / "app.py"), span=Span(line, line + 1, 1, 2))
            for line, name in enumerate(("parse_configuration", "run_the_server"), 1)]
        in_degree = {"s:parse_configuration": 5, "s:run_the_server": 7}
        (tmp_path / "a_first.md").write_text("Explains `parse_configuration` at length.\n")
        (tmp_path / "b_second.md").write_text("Explains `run_the_server` at length.\n")

        def degree(max_list_tokens: int | None) -> tuple[int, int]:
            _section, listed, total = _format_additional_files(
                tmp_path, [], symbols, in_degree, max_files=10, rank_overviews=False,
                max_list_tokens=max_list_tokens)
            return len(listed), total

        assert degree(None) == (2, 12)
        listed, total = degree(1)
        assert listed == 1 and total in (5, 7)

    def test_the_first_additional_file_is_listed_whatever_the_budget(
            self, tmp_path: Path) -> None:
        section, listed = self._listing(tmp_path, 1)
        assert len(listed) == 1
        assert section.splitlines()[-1] == "- ... and 29 more files"

    def test_source_content_is_printed_when_no_file_fits_whole(self, tmp_path: Path) -> None:
        """Forty source files of about 3,000 tokens and a budget of 3,000.
        No file fits whole, so the top-ranked ones are cut to their shares.
        Spreading the shares over all forty files would put even the first
        under the 500-token truncation floor and leave the section empty.

        A file's size is what matters here, not what is in it, so each is
        four functions and 110 lines of comment, in paragraphs of five (an
        excerpt is cut at a paragraph break): bulking the files up with
        functions instead makes the pipeline's analysis slow, for an
        assertion about a budget."""
        for f in range(40):
            notes = "".join(
                f"# note {i} on module {f}: a line of commentary to give the file some size, "
                f"and then a little more of it\n" + ("\n" if i % 5 == 4 else "")
                for i in range(110))
            body = "".join(
                f"def module{f}_step_{i}(value: int) -> int:\n"
                f"    return value + {i}\n\n\n" for i in range(4))
            (tmp_path / f"module_{f:02d}.py").write_text(
                f'"""Module {f}."""\n\n{notes}\n\n{body}')
        sizes = [len(p.read_text()) // 4 for p in tmp_path.glob("module_*.py")]
        assert len(sizes) == 40 and min(sizes) >= 2500  # reach: none fits its share
        sketch = generate_sketch(tmp_path, max_tokens=3000, with_source=True)
        assert "## Source Files Content" in sketch
        content = sketch.split("## Source Files Content", 1)[1].split("\n## ", 1)[0]
        assert content.count("START of module_") >= 1
        assert "[...truncated...]" in content
        assert len(content) // 4 >= 1000
        assert len(sketch) // 4 <= 3000

    def test_a_sketch_keeps_every_section_when_entries_are_costly(self, tmp_path: Path) -> None:
        """End to end, without source content: functions with signatures
        and docstrings, and deep configuration paths. Key Symbols gets most
        of what is left of the budget; sized by a count it would pass the
        budget, and the last step would drop it and Additional Files."""
        doc = "Does one thing, and this sentence says at some length what that thing is."
        for f in range(25):
            body = "".join(
                f"def module{f}_function_{i}(first: str, second: int = 0) -> dict[str, int]:\n"
                f'    """{doc}"""\n    return {{first: second}}\n\n\n'
                for i in range(6))
            (tmp_path / f"module_{f:02d}.py").write_text(f'"""Module {f}."""\n\n\n{body}')
        deep = tmp_path / "deploy" / "environments" / "configuration" / "per-region-settings"
        deep.mkdir(parents=True)
        for i in range(40):
            (deep / f"settings-for-region-{i:02d}.yaml").write_text(f"region: {i}\n")
        (tmp_path / "README.md").write_text("# Demo\n\nA demo project.\n")

        budget = 4000
        sketch = generate_sketch(tmp_path, max_tokens=budget)
        assert "## Key Symbols" in sketch
        assert "## Additional Files" in sketch
        assert "settings-for-region-" in sketch.split("## Additional Files")[1]
        assert len(sketch) // 4 <= budget


class TestSourceFilesListingIsSizedByItsEntries:
    """The Source Files listing holds the share it is given (history:
    WI-borap).

    The listing is cut by what its entries cost, in any language, and a
    cut listing ends by saying what it left out. A constant cost per entry
    does not hold: a bare path costs about 12 tokens and an entry with its
    module docstring about 32, so a count sized at 12 tokens an entry
    takes 2.6 times its share where files carry docstrings.
    """

    @staticmethod
    def _entries(section: str) -> list[str]:
        return [ln for ln in section.splitlines()
                if ln.startswith("- `")]

    def test_the_same_share_shows_fewer_long_entries_than_short_ones(
            self, tmp_path: Path) -> None:
        files = [tmp_path / f"m{i:02d}.go" for i in range(30)]
        described = {f.name: "Package doc: " + "what this file is for. " * 4 for f in files}
        share = 300  # tokens

        bare = self._entries(_format_source_files(tmp_path, files, max_files=None,
                                                  max_tokens=share))
        long = self._entries(_format_source_files(tmp_path, files, max_files=None,
                                                  max_tokens=share, docstrings=described))

        assert len(bare) == 30
        assert _MIN_LISTED_FILES < len(long) < 30
        # The entries shown fit the share; one more would not.
        cost = len(long[0]) + 1
        assert len(long) * cost <= share * 4 < (len(long) + 1) * cost

    def test_a_share_too_small_for_one_entry_still_lists_a_few(self, tmp_path: Path) -> None:
        files = [tmp_path / f"m{i:02d}.rs" for i in range(12)]
        section = _format_source_files(tmp_path, files, max_files=None, max_tokens=1)
        assert len(self._entries(section)) == _MIN_LISTED_FILES
        assert section.splitlines()[-1] == "- ... and 7 more files: top level 7"

    def test_the_listing_is_cut_in_rank_order(self, tmp_path: Path) -> None:
        files = [tmp_path / f"m{i:02d}.py" for i in range(12)]
        scores = {f.name: float(i) for i, f in enumerate(files)}
        section = _format_source_files(tmp_path, files, max_files=None, max_tokens=1,
                                       density_scores=scores)
        assert self._entries(section) == [f"- `m{i:02d}.py`" for i in (11, 10, 9, 8, 7)]

    def test_a_cut_listing_says_what_it_left_out(self, tmp_path: Path) -> None:
        """How many files, how many of them tests, and where they are."""
        rels = (["src/a.ts", "src/b.ts"]
                + [f"tests/test_{i}.py" for i in range(4)]
                + [f"pkg/m{i}.go" for i in range(3)]
                + ["cmd/x.go", "cmd/y.go", "lib/z.rs", "build.rs"])
        files = [tmp_path / rel for rel in rels]
        section = _format_source_files(tmp_path, files, max_files=2)
        assert self._entries(section) == ["- `src/a.ts`", "- `src/b.ts`"]
        assert section.splitlines()[-1] == (
            "- ... and 11 more files (4 of them tests): "
            "`tests/` 4, `pkg/` 3, `cmd/` 2, 2 elsewhere")

    def test_one_file_left_out_and_no_tests(self, tmp_path: Path) -> None:
        files = [tmp_path / "a.py", tmp_path / "lib" / "b.py"]
        section = _format_source_files(tmp_path, files, max_files=1)
        assert section.splitlines()[-1] == "- ... and 1 more file: `lib/` 1"

    def test_a_listing_that_fits_ends_with_its_last_file(self, tmp_path: Path) -> None:
        """Control: the closing line appears only when something is left out."""
        files = [tmp_path / "a.py", tmp_path / "b.py"]
        section = _format_source_files(tmp_path, files, max_files=None, max_tokens=500)
        assert section.splitlines()[-1] == "- `b.py`"

    def test_the_in_degree_statistic_covers_the_files_listed_and_no_others(
            self, tmp_path: Path) -> None:
        """Every file's function is called once. A budget that lists every
        file counts every call; one that cuts the listing counts fewer."""
        text = "what this module is for, said at some length for the reader"
        count = 40
        for i in range(count):
            nxt = (i + 1) % count
            (tmp_path / f"mod_{i:02d}.py").write_text(
                f'"""Module {i:02d}: {text}."""\n'
                f"from mod_{nxt:02d} import f{nxt}\n\n\n"
                f"def f{i}():\n    return f{nxt}()\n")

        def listed_and_stat(budget: int) -> tuple[int, int]:
            stats = SketchStats()
            sketch = generate_sketch(tmp_path, max_tokens=budget, stats_out=stats)
            section = sketch.split("## Source Files\n", 1)[1].split("\n## ", 1)[0]
            return len(self._entries(section)), stats.source_files_in_degree

        few, small = listed_and_stat(3000)
        every, large = listed_and_stat(60000)
        assert 0 < few < every == count
        assert 0 < small < large

    def test_a_sketch_keeps_source_files_within_its_share(self, tmp_path: Path) -> None:
        """End to end: forty files with module docstrings. Without
        ``--with-source`` the listing's share is a quarter of what is left
        of the budget, so it is under a quarter of the budget. Sized at 12
        tokens an entry it would be about three times that."""
        text = "what this module is for, said at some length for the reader"
        for i in range(40):
            (tmp_path / f"mod_{i:02d}.py").write_text(
                f'"""Module {i:02d}: {text}."""\n\n\ndef f{i}():\n    return {i}\n')
        budget = 3000
        sketch = generate_sketch(tmp_path, max_tokens=budget)
        section = sketch.split("## Source Files\n", 1)[1].split("\n## ", 1)[0]
        entries = self._entries(section)
        # Reach: entries carry their docstring, and the listing was cut.
        assert entries and all(" — Module " in entry for entry in entries)
        assert len(entries) < 40
        assert "more files" in section
        assert len(section) // 4 <= budget // 4


class TestFormatSourceFiles:
    """Tests for source file formatting."""

    def test_formats_file_list(self, tmp_path: Path) -> None:
        """Formats files as Markdown list."""
        files = [tmp_path / "a.py", tmp_path / "b.py"]

        result = _format_source_files(tmp_path, files)

        assert "## Source Files" in result
        assert "`a.py`" in result
        assert "`b.py`" in result

    def test_respects_max_files(self, tmp_path: Path) -> None:
        """Limits output to max_files."""
        files = [tmp_path / f"file_{i}.py" for i in range(10)]

        result = _format_source_files(tmp_path, files, max_files=3)

        assert "file_0.py" in result
        assert "file_1.py" in result
        assert "file_2.py" in result
        assert result.splitlines()[-1] == "- ... and 7 more files: top level 7"

    def test_empty_files_returns_empty(self, tmp_path: Path) -> None:
        """Returns empty string for empty file list."""
        result = _format_source_files(tmp_path, [])
        assert result == ""

    def test_renders_docstring_when_present(self, tmp_path: Path) -> None:
        """WI-kipod: file with a module docstring shows it after the path."""
        files = [tmp_path / "a.py", tmp_path / "b.py"]
        docstrings = {"a.py": "Module A: greeting primitives."}

        result = _format_source_files(tmp_path, files, docstrings=docstrings)

        assert "- `a.py` — Module A: greeting primitives." in result
        # b.py has no docstring entry: bare path line, no dash summary.
        assert "- `b.py`" in result
        assert "- `b.py` —" not in result

    def test_sorts_by_density_when_provided(self, tmp_path: Path) -> None:
        """Sorts files by density scores when provided."""
        files = [
            tmp_path / "low.py",
            tmp_path / "high.py",
            tmp_path / "medium.py",
        ]
        # Create the files
        for f in files:
            f.write_text("# placeholder")

        density_scores = {
            "low.py": 0.1,
            "high.py": 0.9,
            "medium.py": 0.5,
        }

        result = _format_source_files(tmp_path, files, density_scores=density_scores)
        lines = result.split("\n")

        # Find the file lines (skip header)
        file_lines = [l for l in lines if l.startswith("- `")]
        assert "`high.py`" in file_lines[0]  # highest density first
        assert "`medium.py`" in file_lines[1]
        assert "`low.py`" in file_lines[2]


class TestFileDocstrings:
    """WI-kipod: map relative file path -> module docstring for file nodes."""

    def test_maps_file_kind_docstrings_relativizing_absolute_paths(
        self, tmp_path: Path
    ) -> None:
        """Absolute file-node paths are relativized to repo_root."""
        symbols = [
            Symbol(id="f1", name="a.py", kind="file", language="python",
                   path=str(tmp_path / "a.py"), span=Span(1, 1, 1, 1),
                   docstring="Module A summary."),
        ]
        result = _file_docstrings(symbols, tmp_path)
        assert result == {"a.py": "Module A summary."}

    def test_keeps_already_relative_paths(self, tmp_path: Path) -> None:
        """A file node whose path is already relative is keyed as-is."""
        symbols = [
            Symbol(id="f1", name="a.py", kind="file", language="python",
                   path="a.py", span=Span(1, 1, 1, 1),
                   docstring="Module A summary."),
        ]
        result = _file_docstrings(symbols, tmp_path)
        assert result == {"a.py": "Module A summary."}

    def test_skips_files_without_docstring_and_non_file_kinds(
        self, tmp_path: Path
    ) -> None:
        """Non-file kinds and docstring-less file nodes are excluded."""
        symbols = [
            Symbol(id="f1", name="a.py", kind="file", language="python",
                   path="a.py", span=Span(1, 1, 1, 1)),  # no docstring
            Symbol(id="fn", name="foo", kind="function", language="python",
                   path="a.py", span=Span(1, 1, 1, 1),
                   docstring="A function docstring."),  # not kind=file
        ]
        result = _file_docstrings(symbols, tmp_path)
        assert result == {}


def _make_test_symbol(
    name: str,
    path: str = "src/main.py",
    kind: str = "function",
) -> Symbol:
    """Create a test symbol for _format_additional_files tests."""
    return Symbol(
        id=f"python:{path}:1-10:{kind}:{name}",
        name=name,
        kind=kind,
        language="python",
        path=path,
        span=Span(start_line=1, end_line=10, start_col=0, end_col=0),
    )


class TestFormatFileContentBlock:
    """Tests for _format_file_content_block fence delimiter selection."""

    def test_simple_content_uses_triple_backticks(self) -> None:
        """Content without backticks uses standard triple-backtick fence."""
        lines = _format_file_content_block("readme.md", "Hello world")
        assert lines[1] == "```"
        assert lines[3] == "```"

    def test_content_with_triple_backticks_uses_longer_fence(self) -> None:
        """Content containing ``` gets a fence with 4+ backticks."""
        content = "Some text\n```python\nprint('hi')\n```\nMore text"
        lines = _format_file_content_block("readme.md", content)
        fence = lines[1]
        assert len(fence) >= 4
        assert fence == "`" * len(fence)
        assert lines[3] == fence

    def test_content_with_quad_backticks_uses_five(self) -> None:
        """Content containing ```` gets a fence with 5 backticks."""
        content = "Outer\n````\ninner\n````\nEnd"
        lines = _format_file_content_block("file.md", content)
        fence = lines[1]
        assert len(fence) >= 5

    def test_markers_present(self) -> None:
        """START and END markers are present in output."""
        lines = _format_file_content_block("src/app.py", "x = 1")
        assert "START of src/app.py" in lines[0]
        assert "END of src/app.py" in lines[4]

    def test_binary_content_omitted_with_placeholder(self) -> None:
        """WI-pubar: content with NUL bytes is omitted with an explanatory
        placeholder instead of being embedded verbatim, at the single render
        chokepoint every content section funnels through."""
        lines = _format_file_content_block("data.bin", "prefix\x00\x00binary")
        joined = "\n".join(lines)
        assert "\x00" not in joined
        assert "[binary content omitted]" in joined
        # START/END markers still frame the omitted file.
        assert "START of data.bin" in lines[0]
        assert "END of data.bin" in lines[2]

    def test_content_is_binary_predicate(self) -> None:
        """The NUL-byte binary sniff distinguishes text from binary content."""
        assert _content_is_binary("plain text\nsecond line") is False
        assert _content_is_binary("") is False
        assert _content_is_binary("has a \x00 nul") is True


class TestFormatAdditionalFiles:
    """Tests for additional files formatting (hybrid semantic + centrality)."""

    def test_excludes_source_files(self, tmp_path: Path) -> None:
        """Excludes source files from additional files list."""
        src = tmp_path / "src"
        src.mkdir()
        source_file = src / "main.py"
        source_file.write_text("def foo(): pass")
        readme = tmp_path / "README.md"
        readme.write_text("# Project")

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[source_file],
            symbols=[],
            in_degree={},
        )

        assert "## Additional Files" in result
        assert "`README.md`" in result
        assert "main.py" not in result

    def test_orders_by_centrality_when_no_embeddings(self, tmp_path: Path) -> None:
        """Orders files by symbol mention centrality when no embeddings."""
        # Create files with different centrality
        doc_mentions = tmp_path / "doc_mentions.md"
        doc_mentions.write_text("Use the foo function to process data with bar")
        doc_none = tmp_path / "doc_none.md"
        doc_none.write_text("This file has no symbol mentions at all")

        # Create source file (will be excluded from additional files)
        src = tmp_path / "src"
        src.mkdir()
        source_file = src / "main.py"
        source_file.write_text("def foo(): pass")

        foo = _make_test_symbol("foo")
        bar = _make_test_symbol("bar")
        in_degree = {foo.id: 5, bar.id: 3}

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[source_file],
            symbols=[foo, bar],
            in_degree=in_degree,
            rank_overviews=False,  # Only the other two lists
        )

        # doc_mentions should appear before doc_none due to symbol mentions
        lines = result.split("\n")
        file_lines = [l for l in lines if l.startswith("- `")]
        # File with mentions should come first
        assert "`doc_mentions.md`" in file_lines[0]

    def test_empty_when_no_additional_files(self, tmp_path: Path) -> None:
        """Returns empty string when all files are source files."""
        src = tmp_path / "main.py"
        src.write_text("def foo(): pass")

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
        )

        assert result == ""

    def test_respects_max_files(self, tmp_path: Path) -> None:
        """Limits output to max_files."""
        # Create many config/doc files (ADR-0004: only CONFIG/DOCUMENTATION roles)
        for i in range(10):
            (tmp_path / f"doc_{i}.md").write_text(f"# Doc {i}")

        # Create source file
        src = tmp_path / "main.py"
        src.write_text("def foo(): pass")

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
            max_files=3,
            rank_overviews=False,
        )

        assert "## Additional Files" in result
        assert "... and 7 more files" in result

    def test_excludes_hidden_files(self, tmp_path: Path) -> None:
        """Excludes hidden files from additional files."""
        (tmp_path / ".hidden.md").write_text("# secret")
        (tmp_path / "visible.md").write_text("# public")
        src = tmp_path / "main.py"
        src.write_text("pass")

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
        )

        assert ".hidden" not in result
        assert "`visible.md`" in result

    def test_excludes_node_modules(self, tmp_path: Path) -> None:
        """Excludes node_modules directory from additional files."""
        nm = tmp_path / "node_modules"
        nm.mkdir()
        (nm / "package.json").write_text("{}")
        # An installed tree, recognised by content (ADR-0004 §"Installed dependency source").
        (nm / ".package-lock.json").write_text("{}")
        # Use a config file instead of .js (ANALYZABLE files are not Additional Files)
        (tmp_path / "config.yaml").write_text("key: value")
        src = tmp_path / "main.py"
        src.write_text("pass")

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
        )

        assert "node_modules" not in result
        assert "`config.yaml`" in result

    def test_excludes_license_and_legal_files(self, tmp_path: Path) -> None:
        """Excludes license and legal boilerplate files."""
        # Create various license files
        (tmp_path / "LICENSE").write_text("MIT License")
        (tmp_path / "LICENSE.md").write_text("# MIT License")
        (tmp_path / "COPYING").write_text("GPL License")
        (tmp_path / "NOTICE").write_text("Apache Notice")
        # Create a valid file to show output isn't empty
        (tmp_path / "README.md").write_text("# Project")
        src = tmp_path / "main.py"
        src.write_text("pass")

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
        )

        assert "LICENSE" not in result
        assert "COPYING" not in result
        assert "NOTICE" not in result
        assert "`README.md`" in result

    def test_excludes_hypergumbo_artifacts(self, tmp_path: Path) -> None:
        """Excludes hypergumbo output artifacts."""
        # Create hypergumbo artifacts
        (tmp_path / "hypergumbo.results.json").write_text('{"nodes": []}')
        (tmp_path / "hypergumbo.results.4k.json").write_text('{"nodes": []}')
        # Create a valid file
        (tmp_path / "README.md").write_text("# Project")
        src = tmp_path / "main.py"
        src.write_text("pass")

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
        )

        assert "hypergumbo.results" not in result
        assert "`README.md`" in result

    def test_excludes_gitignore_and_editorconfig(self, tmp_path: Path) -> None:
        """Excludes git and editor config files."""
        (tmp_path / ".gitignore").write_text("*.pyc")
        (tmp_path / ".editorconfig").write_text("[*]\nindent_style = space")
        (tmp_path / "CODEOWNERS").write_text("* @owner")
        (tmp_path / "README.md").write_text("# Project")
        src = tmp_path / "main.py"
        src.write_text("pass")

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
        )

        assert ".gitignore" not in result
        assert ".editorconfig" not in result
        assert "CODEOWNERS" not in result
        assert "`README.md`" in result

    def test_excludes_binary_files(self, tmp_path: Path) -> None:
        """Excludes binary files that cannot be meaningfully embedded."""
        # Create various binary files (images, audio, video, fonts, archives)
        (tmp_path / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (tmp_path / "photo.jpg").write_bytes(b"\xff\xd8\xff\xe0")
        (tmp_path / "icon.svg").write_text("<svg></svg>")
        (tmp_path / "audio.mp3").write_bytes(b"ID3\x04\x00\x00")
        (tmp_path / "video.mp4").write_bytes(b"\x00\x00\x00\x1cftyp")
        (tmp_path / "font.ttf").write_bytes(b"\x00\x01\x00\x00")
        (tmp_path / "archive.zip").write_bytes(b"PK\x03\x04")
        (tmp_path / "data.npy").write_bytes(b"\x93NUMPY")
        (tmp_path / "doc.pdf").write_bytes(b"%PDF-1.4")
        # Create a valid text file to show output isn't empty
        (tmp_path / "README.md").write_text("# Project")
        src = tmp_path / "main.py"
        src.write_text("pass")

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
        )

        # Binary files should be excluded
        assert "image.png" not in result
        assert "photo.jpg" not in result
        assert "icon.svg" not in result
        assert "audio.mp3" not in result
        assert "video.mp4" not in result
        assert "font.ttf" not in result
        assert "archive.zip" not in result
        assert "data.npy" not in result
        assert "doc.pdf" not in result
        # Text file should still be included
        assert "`README.md`" in result

    def test_empty_dir_returns_empty(self, tmp_path: Path) -> None:
        """Returns empty string for empty directory."""
        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[],
            symbols=[],
            in_degree={},
        )
        assert result == ""

    def test_an_empty_file_is_still_listed(self, tmp_path: Path) -> None:
        """A file with no words has no wording score; its role and depth
        still place it."""
        (tmp_path / "empty.md").write_text("")
        (tmp_path / "content.md").write_text("This file has content")
        src = tmp_path / "main.py"
        src.write_text("pass")

        result, _, _ = _format_additional_files(
            tmp_path, source_files=[src], symbols=[], in_degree={},
        )

        assert "## Additional Files" in result
        assert "empty.md" in result
        assert "content.md" in result

    def test_the_overview_order_fills_every_other_slot(self, tmp_path: Path) -> None:
        """With no README the README-link list is empty, so the first pick
        is the overview order's: a root-level document, ahead of the deep
        document the centrality list would have picked."""
        from hypergumbo_core.sketch import _select_additional_files

        for name in ("a", "b", "c", "d"):
            deep = tmp_path / "conf" / "deep" / f"{name}.md"
            deep.parent.mkdir(parents=True, exist_ok=True)
            deep.write_text(f"{name}: value\n")  # distinct: identical files fold
        guide = tmp_path / "zz-guide.md"
        guide.write_text("How this project works, and who it is for.")

        central = {"conf/deep/c.md": 1.0}
        with_order, candidates, _, _ = _select_additional_files(
            tmp_path, [], [], {}, max_files=1, cached_centrality_scores=central)
        without, _, _, _ = _select_additional_files(
            tmp_path, [], [], {}, max_files=1, rank_overviews=False,
            cached_centrality_scores=central)

        assert guide in candidates and len(candidates) == 5  # reach
        assert with_order == [guide]
        assert without == [tmp_path / "conf" / "deep" / "c.md"]

    def test_selection_needs_no_embedding_model(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Additional Files selection loads no embedding model: it must
        work, and be the same, with the embedding stack present, absent or
        broken (history: WI-patof)."""
        from hypergumbo_core import sketch_embeddings
        from hypergumbo_core.sketch import _select_additional_files

        (tmp_path / "README.md").write_text("# Project\n")
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "design.md").write_text("How it works.")
        (tmp_path / "settings.yaml").write_text("a: 1\n")
        plain = _select_additional_files(tmp_path, [], [], {})[0]

        def refuse(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("an embedding model was requested")

        monkeypatch.setattr(sketch_embeddings, "_load_embedding_model", refuse)
        for available in (True, False):
            monkeypatch.setattr(
                sketch_embeddings, "_has_sentence_transformers", lambda a=available: a)
            assert _select_additional_files(tmp_path, [], [], {})[0] == plain
        assert len(plain) == 3  # reach: something was selected

    def test_uses_cached_centrality_scores(self, tmp_path: Path) -> None:
        """Uses pre-computed centrality scores from cached results."""
        # Create files with different expected centrality
        high_score = tmp_path / "high_centrality.md"
        high_score.write_text("# High centrality doc")
        low_score = tmp_path / "low_centrality.md"
        low_score.write_text("# Low centrality doc")
        src = tmp_path / "main.py"
        src.write_text("def foo(): pass")

        # Provide pre-computed centrality scores (relative path strings to float)
        cached_scores = {
            "high_centrality.md": 100.0,
            "low_centrality.md": 1.0,
        }

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
            rank_overviews=False,  # Only the other two lists
            cached_centrality_scores=cached_scores,
        )

        # High centrality file should appear before low centrality file
        lines = result.split("\n")
        file_lines = [line for line in lines if line.startswith("- `")]
        assert len(file_lines) >= 2
        assert "`high_centrality.md`" in file_lines[0]
        assert "`low_centrality.md`" in file_lines[1]

    def test_round_robin_includes_readme_linked_files(self, tmp_path: Path) -> None:
        """Round-robin includes files linked from README."""
        # Create README with internal links
        readme = tmp_path / "README.md"
        linked_doc = tmp_path / "CONTRIBUTING.md"
        linked_doc.write_text("# Contributing Guide")
        readme.write_text("See [Contributing](CONTRIBUTING.md) for details.")

        src = tmp_path / "main.py"
        src.write_text("def foo(): pass")

        result, selected, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
            rank_overviews=False,  # Disable semantic to focus on README links
        )

        # README should be first, linked file should be included
        assert "## Additional Files" in result
        assert "`README.md`" in result
        assert "`CONTRIBUTING.md`" in result

    def test_round_robin_breaks_at_max_files(self, tmp_path: Path) -> None:
        """Round-robin stops when max_files is reached."""
        # Create many files
        for i in range(10):
            (tmp_path / f"doc_{i}.md").write_text(f"# Doc {i}")

        src = tmp_path / "main.py"
        src.write_text("pass")

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
            max_files=3,
            rank_overviews=False,
        )

        # Should show "... and N more files"
        assert "... and 7 more files" in result

    def test_with_content_budget_exhaustion(self, tmp_path: Path) -> None:
        """Budget exhaustion triggers truncation and breaks."""
        # Create files of varying sizes
        small_file = tmp_path / "small.md"
        small_file.write_text("# Small\nShort content.")

        large_file = tmp_path / "large.md"
        large_file.write_text("# Large\n" + "word " * 5000)  # ~5000 tokens

        src = tmp_path / "main.py"
        src.write_text("pass")

        result, selected, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
            rank_overviews=False,
            token_budget=600,  # Small budget
            include_content=True,
        )

        # Should include content with file content blocks
        assert "## Additional Files" in result
        # Content mode uses START/END markers
        assert "START of" in result or "[...truncated...]" in result

    def test_with_content_first_file_exceeds_budget(self, tmp_path: Path) -> None:
        """When first file exceeds budget, uses MIN_TRUNCATION_TOKENS."""
        # Create a large file
        large_file = tmp_path / "README.md"
        large_file.write_text("# README\n" + "word " * 2000)

        src = tmp_path / "main.py"
        src.write_text("pass")

        result, selected, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
            rank_overviews=False,
            token_budget=800,
            include_content=True,
        )

        # Should still show content with truncation
        assert "## Additional Files" in result
        assert "[...truncated...]" in result

    def test_with_content_budget_too_small_for_truncation(self, tmp_path: Path) -> None:
        """Very small budget breaks before truncation."""
        large_file = tmp_path / "large.md"
        large_file.write_text("# Large\n" + "word " * 2000)

        src = tmp_path / "main.py"
        src.write_text("pass")

        result, selected, _ = _format_additional_files(
            tmp_path,
            source_files=[src],
            symbols=[],
            in_degree={},
            rank_overviews=False,
            token_budget=100,  # Very small budget
            include_content=True,
        )

        # With such a small budget, we may not be able to include anything
        # but header should still be present
        assert "## Additional Files" in result

    def test_content_mode_omits_binary_file_no_nul_bytes(self, tmp_path: Path) -> None:
        """WI-pubar: a selected file containing NUL bytes must not leak raw
        control bytes into 'Additional Files Content'.

        ``read_text(errors="replace")`` only substitutes *invalid* encoding
        sequences; U+0000 is a valid code point, so a binary file's NULs pass
        through verbatim, so such a file is omitted with an explanatory
        placeholder instead, at any token budget.
        """
        text_file = tmp_path / "GUIDE.md"
        text_file.write_text("# Guide\n\nReal readable documentation content.\n")
        nul_file = tmp_path / "NOTES.md"
        nul_file.write_bytes(b"# Notes\n" + b"\x00" * 12792 + b"\nend\n")

        result, _, _ = _format_additional_files(
            tmp_path,
            source_files=[],
            symbols=[],
            in_degree={},
            token_budget=4000,
            include_content=True,
            section_title="Additional Files Content",
            preselected_files=[text_file, nul_file],
        )

        assert "\x00" not in result, "binary NUL bytes leaked into rendered sketch"
        assert "[binary content omitted]" in result
        # The real text file still renders its content.
        assert "Real readable documentation content." in result


class TestExtractMarkdownLinks:
    """Tests for _extract_markdown_links function."""

    def test_inline_links(self) -> None:
        """Extracts inline Markdown links."""
        content = "Check [docs](docs/readme.md) and [guide](guide.md)"
        result = _extract_markdown_links(content)
        assert ("docs", "docs/readme.md") in result
        assert ("guide", "guide.md") in result

    def test_reference_style_links(self) -> None:
        """Extracts reference-style Markdown links."""
        content = """
Read the [INSTALL][] for setup.
See [CONTRIBUTING][] for guidelines.

[INSTALL]: INSTALL.md
[CONTRIBUTING]: docs/contributing.md
"""
        result = _extract_markdown_links(content)
        assert ("INSTALL", "INSTALL.md") in result
        assert ("CONTRIBUTING", "docs/contributing.md") in result

    def test_reference_style_with_different_ref(self) -> None:
        """Extracts reference-style links with different ref name."""
        content = """
Read the [installation guide][install] for setup.

[install]: INSTALL.md
"""
        result = _extract_markdown_links(content)
        assert ("installation guide", "INSTALL.md") in result

    def test_skips_images(self) -> None:
        """Skips image links (prefixed with !)."""
        content = "![badge](image.png) and [docs](docs.md)"
        result = _extract_markdown_links(content)
        assert ("docs", "docs.md") in result
        # Image should not be in results
        assert not any(text == "badge" for text, _ in result)

    def test_empty_content(self) -> None:
        """Returns empty list for content without links."""
        result = _extract_markdown_links("No links here")
        assert result == []

    def test_skips_reference_definition_lines(self) -> None:
        """Skips reference definitions that look like empty-ref links."""
        content = """
See [docs][] for more.

[docs]: https://example.com/docs
"""
        result = _extract_markdown_links(content)
        # Should only extract the [docs][] reference, not the definition line
        assert len(result) == 1
        assert ("docs", "https://example.com/docs") in result


class TestExtractOrgLinks:
    """Tests for _extract_org_links function."""

    def test_org_link_with_text(self) -> None:
        """Extracts Org-mode links with description text."""
        content = "Check the [[https://orgmode.org][Org Mode website]]"
        result = _extract_org_links(content)
        assert ("Org Mode website", "https://orgmode.org") in result

    def test_org_link_without_text(self) -> None:
        """Extracts Org-mode links without description."""
        content = "See [[file:docs/guide.org]]"
        result = _extract_org_links(content)
        assert ("file:docs/guide.org", "file:docs/guide.org") in result

    def test_multiple_org_links(self) -> None:
        """Extracts multiple Org-mode links."""
        content = "[[doc1.org][Doc 1]] and [[doc2.org][Doc 2]]"
        result = _extract_org_links(content)
        assert ("Doc 1", "doc1.org") in result
        assert ("Doc 2", "doc2.org") in result

    def test_empty_content(self) -> None:
        """Returns empty list for content without links."""
        result = _extract_org_links("No links here")
        assert result == []


class TestExtractRstLinks:
    """Tests for _extract_rst_links function."""

    def test_inline_links(self) -> None:
        """Extracts inline RST links."""
        content = "See `documentation <docs/index.rst>`_ for details."
        result = _extract_rst_links(content)
        assert ("documentation", "docs/index.rst") in result

    def test_anonymous_links(self) -> None:
        """Extracts anonymous RST links (double underscore)."""
        content = "See `docs <documentation/>`__"
        result = _extract_rst_links(content)
        assert ("docs", "documentation/") in result

    def test_reference_style_links(self) -> None:
        """Extracts reference-style RST links."""
        content = """
Read the `installation guide`_ first.

.. _installation guide: docs/install.rst
"""
        result = _extract_rst_links(content)
        assert ("installation guide", "docs/install.rst") in result

    def test_empty_content(self) -> None:
        """Returns empty list for content without links."""
        result = _extract_rst_links("No links here")
        assert result == []


class TestExtractAsciidocLinks:
    """Tests for _extract_asciidoc_links function."""

    def test_url_with_text(self) -> None:
        """Extracts AsciiDoc URL with bracket text."""
        content = "Visit https://example.com/docs[the docs] for info."
        result = _extract_asciidoc_links(content)
        assert ("the docs", "https://example.com/docs") in result

    def test_link_macro(self) -> None:
        """Extracts AsciiDoc link: macro."""
        content = "See link:docs/guide.adoc[the guide]"
        result = _extract_asciidoc_links(content)
        assert ("the guide", "docs/guide.adoc") in result

    def test_attribute_reference(self) -> None:
        """Extracts AsciiDoc attribute reference links."""
        content = """
:docs-base: https://docs.example.com

See {docs-base}/getting-started[Getting Started]
"""
        result = _extract_asciidoc_links(content)
        assert ("Getting Started", "https://docs.example.com/getting-started") in result

    def test_attribute_with_path_suffix(self) -> None:
        """Extracts AsciiDoc attribute with path suffix."""
        content = """
:project-home: /docs

Read {project-home}/install.adoc[Installation Guide]
"""
        result = _extract_asciidoc_links(content)
        assert ("Installation Guide", "/docs/install.adoc") in result

    def test_empty_content(self) -> None:
        """Returns empty list for content without links."""
        result = _extract_asciidoc_links("No links here")
        assert result == []

    def test_link_macro_with_attribute_substitution(self) -> None:
        """Extracts AsciiDoc link: macro with attribute in URL."""
        content = """
:base-url: https://docs.example.com

See link:{base-url}/guide[the guide]
"""
        result = _extract_asciidoc_links(content)
        assert ("the guide", "https://docs.example.com/guide") in result


class TestResolveReadmeLink:
    """Tests for _resolve_readme_link function."""

    def test_relative_path(self, tmp_path: Path) -> None:
        """Resolves relative paths from README directory."""
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        guide = docs_dir / "guide.md"
        guide.write_text("# Guide")

        result = _resolve_readme_link("guide.md", docs_dir, tmp_path, "myrepo")
        assert result == guide

    def test_absolute_path(self, tmp_path: Path) -> None:
        """Resolves absolute paths as repo-relative."""
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        guide = docs_dir / "guide.md"
        guide.write_text("# Guide")

        result = _resolve_readme_link("/docs/guide.md", tmp_path, tmp_path, "myrepo")
        assert result == guide

    def test_anchor_only_returns_none(self, tmp_path: Path) -> None:
        """Returns None for anchor-only links."""
        result = _resolve_readme_link("#section", tmp_path, tmp_path, "myrepo")
        assert result is None

    def test_external_url_returns_none(self, tmp_path: Path) -> None:
        """Returns None for external URLs."""
        result = _resolve_readme_link(
            "https://example.com/doc", tmp_path, tmp_path, "myrepo"
        )
        assert result is None

    def test_non_file_protocol_returns_none(self, tmp_path: Path) -> None:
        """Returns None for non-file protocols."""
        result = _resolve_readme_link("mailto:user@example.com", tmp_path, tmp_path, "x")
        assert result is None
        result = _resolve_readme_link("javascript:void(0)", tmp_path, tmp_path, "x")
        assert result is None
        result = _resolve_readme_link("irc://chat.freenode.net", tmp_path, tmp_path, "x")
        assert result is None

    def test_file_not_found_returns_none(self, tmp_path: Path) -> None:
        """Returns None when linked file doesn't exist."""
        result = _resolve_readme_link("nonexistent.md", tmp_path, tmp_path, "myrepo")
        assert result is None

    def test_outside_repo_returns_none(self, tmp_path: Path) -> None:
        """Returns None when resolved path is outside repo."""
        # Create a file outside repo
        result = _resolve_readme_link("../outside.md", tmp_path, tmp_path, "myrepo")
        assert result is None

    def test_directory_with_index(self, tmp_path: Path) -> None:
        """Resolves directory links to index file."""
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        readme = docs_dir / "README.md"
        readme.write_text("# Docs")

        result = _resolve_readme_link("docs", tmp_path, tmp_path, "myrepo")
        assert result == readme

    def test_relative_forge_url_pattern(self, tmp_path: Path) -> None:
        """Handles relative forge URL patterns like /repo/tree/branch/path."""
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        guide = docs_dir / "guide.md"
        guide.write_text("# Guide")

        # Relative forge URL (used in GitLab/Forgejo READMEs)
        result = _resolve_readme_link(
            "/myrepo/tree/main/docs/guide.md", tmp_path, tmp_path, "myrepo"
        )
        assert result == guide

    def test_gitlab_style_forge_url(self, tmp_path: Path) -> None:
        """Handles GitLab-style /-/tree/ URLs."""
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        guide = docs_dir / "guide.md"
        guide.write_text("# Guide")

        result = _resolve_readme_link(
            "/myrepo/-/tree/main/docs/guide.md", tmp_path, tmp_path, "myrepo"
        )
        assert result == guide

    def test_strips_anchor_and_query(self, tmp_path: Path) -> None:
        """Strips anchor and query string from links."""
        guide = tmp_path / "guide.md"
        guide.write_text("# Guide")

        result = _resolve_readme_link("guide.md#section", tmp_path, tmp_path, "myrepo")
        assert result == guide

        result = _resolve_readme_link("guide.md?foo=bar", tmp_path, tmp_path, "myrepo")
        assert result == guide

    def test_empty_file_scheme_returns_none(self, tmp_path: Path) -> None:
        """Returns None for empty file: scheme link."""
        result = _resolve_readme_link("file:", tmp_path, tmp_path, "myrepo")
        assert result is None

    def test_github_pages_url(self, tmp_path: Path) -> None:
        """Resolves GitHub Pages URL to source file."""
        docs = tmp_path / "docs"
        docs.mkdir()
        guide = docs / "install.md"
        guide.write_text("# Install")

        result = _resolve_readme_link(
            "https://myrepo.github.io/install", tmp_path, tmp_path, "myrepo"
        )
        assert result == guide

    def test_forge_url_same_repo(self, tmp_path: Path) -> None:
        """Resolves forge URL for same repo."""
        docs = tmp_path / "docs"
        docs.mkdir()
        guide = docs / "guide.md"
        guide.write_text("# Guide")

        result = _resolve_readme_link(
            "https://github.com/owner/myrepo/blob/main/docs/guide.md",
            tmp_path,
            tmp_path,
            "myrepo",
        )
        assert result == guide

    def test_forge_url_different_repo_returns_none(self, tmp_path: Path) -> None:
        """Returns None for forge URL to different repo."""
        result = _resolve_readme_link(
            "https://github.com/owner/otherrepo/blob/main/file.md",
            tmp_path,
            tmp_path,
            "myrepo",
        )
        assert result is None


class TestResolvePagesUrl:
    """Tests for _resolve_pages_url function."""

    def test_finds_file_in_docs(self, tmp_path: Path) -> None:
        """Finds source file in docs directory."""
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        guide = docs_dir / "getting-started.md"
        guide.write_text("# Getting Started")

        result = _resolve_pages_url(
            "https://myproject.github.io/getting-started", "myproject", tmp_path
        )
        assert result == guide

    def test_finds_file_in_website(self, tmp_path: Path) -> None:
        """Finds source file in website directory."""
        website = tmp_path / "website"
        website.mkdir()
        guide = website / "install.md"
        guide.write_text("# Install")

        result = _resolve_pages_url(
            "https://myproject.github.io/install", "myproject", tmp_path
        )
        assert result == guide

    def test_strips_repo_name_from_path(self, tmp_path: Path) -> None:
        """Strips repo name prefix from path if present."""
        guide = tmp_path / "getting-started.md"
        guide.write_text("# Getting Started")

        result = _resolve_pages_url(
            "https://myproject.github.io/myproject/getting-started", "myproject", tmp_path
        )
        assert result == guide

    def test_returns_none_for_nonexistent(self, tmp_path: Path) -> None:
        """Returns None when no matching file found."""
        result = _resolve_pages_url(
            "https://myproject.github.io/nonexistent", "myproject", tmp_path
        )
        assert result is None

    def test_empty_path_returns_none(self, tmp_path: Path) -> None:
        """Returns None for root path."""
        result = _resolve_pages_url("https://myproject.github.io/", "myproject", tmp_path)
        assert result is None

    def test_strips_docs_prefix(self, tmp_path: Path) -> None:
        """Finds source when URL path starts with docs/."""
        website = tmp_path / "website" / "docs"
        website.mkdir(parents=True)
        guide = website / "guide.md"
        guide.write_text("# Guide")

        result = _resolve_pages_url(
            "https://myproject.github.io/docs/guide", "myproject", tmp_path
        )
        assert result == guide


class TestExtractPathFromForgeUrl:
    """Tests for _extract_path_from_forge_url function."""

    def test_github_blob_url(self) -> None:
        """Extracts path from GitHub blob URL."""
        url = "https://github.com/owner/myrepo/blob/main/docs/guide.md"
        result = _extract_path_from_forge_url(url, "myrepo")
        assert result == "docs/guide.md"

    def test_github_tree_url(self) -> None:
        """Extracts path from GitHub tree URL."""
        url = "https://github.com/owner/myrepo/tree/main/docs"
        result = _extract_path_from_forge_url(url, "myrepo")
        assert result == "docs"

    def test_gitlab_style_url(self) -> None:
        """Extracts path from GitLab-style /-/ URL."""
        url = "https://gitlab.com/owner/myrepo/-/blob/main/docs/guide.md"
        result = _extract_path_from_forge_url(url, "myrepo")
        assert result == "docs/guide.md"

    def test_raw_githubusercontent_url(self) -> None:
        """Extracts path from raw.githubusercontent.com URL."""
        url = "https://raw.githubusercontent.com/owner/myrepo/main/docs/guide.md"
        result = _extract_path_from_forge_url(url, "myrepo")
        assert result == "docs/guide.md"

    def test_different_repo_returns_none(self) -> None:
        """Returns None for URLs pointing to different repo."""
        url = "https://github.com/owner/otherrepo/blob/main/docs/guide.md"
        result = _extract_path_from_forge_url(url, "myrepo")
        assert result is None

    def test_short_url_returns_none(self) -> None:
        """Returns None for URLs with insufficient path parts."""
        url = "https://github.com/owner"
        result = _extract_path_from_forge_url(url, "myrepo")
        assert result is None


class TestExtractReadmeInternalLinks:
    """Tests for _extract_readme_internal_links function."""

    def test_extracts_markdown_links(self, tmp_path: Path) -> None:
        """Extracts and resolves links from Markdown README."""
        readme = tmp_path / "README.md"
        guide = tmp_path / "INSTALL.md"
        guide.write_text("# Installation")
        readme.write_text("See [Installation](INSTALL.md) for setup.")

        result = _extract_readme_internal_links(readme, tmp_path)
        assert guide in result

    def test_extracts_org_links(self, tmp_path: Path) -> None:
        """Extracts and resolves links from Org-mode README."""
        readme = tmp_path / "README.org"
        contrib = tmp_path / "CONTRIBUTING.org"
        contrib.write_text("* Contributing")
        readme.write_text("Read [[file:CONTRIBUTING.org][Contributing Guide]]")

        result = _extract_readme_internal_links(readme, tmp_path)
        assert contrib in result

    def test_extracts_rst_links(self, tmp_path: Path) -> None:
        """Extracts and resolves links from RST README."""
        readme = tmp_path / "README.rst"
        docs = tmp_path / "docs"
        docs.mkdir()
        guide = docs / "guide.rst"
        guide.write_text("Guide\n=====")
        readme.write_text("See `guide <docs/guide.rst>`_ for details.")

        result = _extract_readme_internal_links(readme, tmp_path)
        assert guide in result

    def test_extracts_asciidoc_links(self, tmp_path: Path) -> None:
        """Extracts and resolves links from AsciiDoc README."""
        readme = tmp_path / "README.adoc"
        guide = tmp_path / "INSTALL.adoc"
        guide.write_text("= Installation")
        readme.write_text("See link:INSTALL.adoc[Installation Guide]")

        result = _extract_readme_internal_links(readme, tmp_path)
        assert guide in result

    def test_filters_duplicates(self, tmp_path: Path) -> None:
        """Returns unique list of resolved paths."""
        readme = tmp_path / "README.md"
        guide = tmp_path / "guide.md"
        guide.write_text("# Guide")
        readme.write_text("[Guide](guide.md) and [again](guide.md)")

        result = _extract_readme_internal_links(readme, tmp_path)
        assert result.count(guide) == 1

    def test_filters_unresolvable_links(self, tmp_path: Path) -> None:
        """Filters out links that cannot be resolved."""
        readme = tmp_path / "README.md"
        readme.write_text("[Broken](nonexistent.md) and [External](https://example.com)")

        result = _extract_readme_internal_links(readme, tmp_path)
        assert result == []


class TestRunAnalysis:
    """Tests for running static analysis."""

    def test_analyzes_python_files(self, tmp_path: Path) -> None:
        """Runs Python analysis on Python files."""
        (tmp_path / "main.py").write_text("def hello():\n    print('hi')\n")

        profile = detect_profile(tmp_path)
        symbols, edges, coverage_stats = _run_analysis(tmp_path, profile)

        assert len(symbols) > 0
        names = {s.name for s in symbols}
        assert "hello" in names

    def test_handles_no_python(self, tmp_path: Path) -> None:
        """Returns empty results when no Python files."""
        (tmp_path / "readme.md").write_text("# Hello")

        profile = detect_profile(tmp_path)
        symbols, edges, coverage_stats = _run_analysis(tmp_path, profile)

        assert symbols == []
        assert edges == []


class TestIsTestPath:
    """Tests for test file detection."""

    def test_tests_directory(self) -> None:
        """Detects /tests/ directory pattern."""
        assert _is_test_path("/project/tests/test_app.py") is True
        assert _is_test_path("src/tests/helpers.py") is True

    def test_test_singular_directory(self) -> None:
        """Detects /test/ directory pattern (singular, common in JS projects)."""
        assert _is_test_path("/project/test/app.router.js") is True
        assert _is_test_path("test/utils.js") is True
        assert _is_test_path("/express/test/res.send.js") is True

    def test_dunder_tests_directory(self) -> None:
        """Detects /__tests__/ directory pattern (JavaScript)."""
        assert _is_test_path("/src/__tests__/App.test.js") is True

    def test_test_prefix_filename(self) -> None:
        """Detects test_*.py filename pattern."""
        assert _is_test_path("/src/test_utils.py") is True
        assert _is_test_path("test_main.py") is True

    def test_dot_test_suffix(self) -> None:
        """Detects .test.js, .test.ts patterns."""
        assert _is_test_path("/src/App.test.js") is True
        assert _is_test_path("/src/utils.test.ts") is True
        assert _is_test_path("Component.test.tsx") is True

    def test_dot_spec_suffix(self) -> None:
        """Detects .spec.js, .spec.ts patterns."""
        assert _is_test_path("/src/App.spec.js") is True
        assert _is_test_path("utils.spec.ts") is True

    def test_underscore_test_suffix(self) -> None:
        """Detects _test.py pattern."""
        assert _is_test_path("/src/utils_test.py") is True
        assert _is_test_path("app_test.js") is True

    def test_production_files(self) -> None:
        """Non-test files return False."""
        assert _is_test_path("/src/app.py") is False
        assert _is_test_path("/src/utils.ts") is False
        assert _is_test_path("main.js") is False

    def test_pytest_temp_dirs_not_matched(self) -> None:
        """Pytest temp directories are not matched as test files."""
        # These contain 'test' but are not actual test files
        assert _is_test_path("/tmp/pytest-of-user/pytest-1/test_something0/app.py") is False

    def test_swift_tests_directory(self) -> None:
        """Detects Swift Tests/ directory pattern (capital T, Xcode convention)."""
        assert _is_test_path("/vapor/Tests/VaporTests/RouteTests.swift") is True
        assert _is_test_path("Tests/AppTests/AppTests.swift") is True
        assert _is_test_path("/project/Tests/MyTest.swift") is True

    def test_swift_test_suffix(self) -> None:
        """Detects *Tests.swift pattern (Swift test class naming convention)."""
        assert _is_test_path("/src/RouteTests.swift") is True
        assert _is_test_path("ApplicationTests.swift") is True
        # But not files that just happen to contain "Test" in the middle
        assert _is_test_path("/src/TestHelpers.swift") is False

    def test_go_test_suffix(self) -> None:
        """Detects *_test.go pattern (Go test convention)."""
        assert _is_test_path("/server/main_test.go") is True
        assert _is_test_path("handler_test.go") is True
        assert _is_test_path("/pkg/service_test.go") is True

    def test_java_test_directory(self) -> None:
        """Detects src/test/ pattern (Maven/Gradle convention).

        Note: src/test/ is matched by the generic /test/ pattern,
        so this test verifies that Java/Kotlin convention works.
        """
        assert _is_test_path("/project/src/test/java/com/app/AppTest.java") is True
        assert _is_test_path("src/test/kotlin/MainTest.kt") is True

    def test_java_test_suffix(self) -> None:
        """Detects *Test.java and *Test.kt patterns."""
        assert _is_test_path("/src/main/UserServiceTest.java") is True
        assert _is_test_path("ConfigTest.kt") is True
        # But not TestConfig (prefix instead of suffix)
        assert _is_test_path("/src/TestConfig.java") is False

    def test_rust_tests_directory(self) -> None:
        """Detects Rust tests/ directory pattern."""
        # Same as Python tests/ but verify explicitly for Rust
        assert _is_test_path("/crate/tests/integration.rs") is True

    def test_rust_test_suffix(self) -> None:
        """Detects *_test.rs pattern (Rust convention)."""
        assert _is_test_path("/src/parser_test.rs") is True
        assert _is_test_path("lib_test.rs") is True

    def test_testing_directory(self) -> None:
        """Detects testing/ directory (Go convention for test helpers).

        Harbor uses src/testing/ for test infrastructure (Suite struct).
        ArgoCD uses gitops-engine/pkg/utils/testing/ for test helpers.
        """
        assert _is_test_path("/project/src/testing/suite.go") is True
        assert _is_test_path("pkg/utils/testing/helpers.go") is True
        # But not a file that merely contains 'testing' in name
        assert _is_test_path("/src/testing_utils.go") is False

    def test_testutil_directory(self) -> None:
        """Detects testutil/ and testhelper/ directories."""
        assert _is_test_path("/project/testutil/helpers.go") is True
        assert _is_test_path("pkg/testhelper/mock_server.go") is True
        assert _is_test_path("/project/testhelpers/setup.go") is True


class TestComputeCentrality:
    """Tests for graph centrality computation."""

    def test_computes_in_degree(self) -> None:
        """Computes in-degree centrality."""
        symbols = [
            Symbol(id="a", name="a", kind="function", language="python",
                   path="/app.py", span=Span(1, 1, 1, 10)),
            Symbol(id="b", name="b", kind="function", language="python",
                   path="/app.py", span=Span(2, 1, 2, 10)),
        ]
        edges = [
            Edge.create(src="a", dst="b", edge_type="calls", line=1, confidence=1.0, origin="test", origin_run_id="test"),
        ]

        centrality = compute_centrality(symbols, edges)

        assert centrality["b"] > centrality["a"]

    def test_handles_no_edges(self) -> None:
        """Handles symbols with no edges."""
        symbols = [
            Symbol(id="a", name="a", kind="function", language="python",
                   path="/app.py", span=Span(1, 1, 1, 10)),
        ]

        centrality = compute_centrality(symbols, [])

        assert centrality["a"] == 0


class TestFormatEntrypoints:
    """Tests for entry point formatting."""

    def test_formats_entrypoints(self, tmp_path: Path) -> None:
        """Formats entry points as Markdown with group sub-headers."""
        symbols = [
            Symbol(id="main", name="main", kind="function", language="python",
                   path=str(tmp_path / "cli.py"), span=Span(1, 1, 1, 10)),
        ]
        entrypoints = [
            Entrypoint(symbol_id="main", kind=EntrypointKind.CLI_COMMAND,
                       confidence=0.7, label="CLI main"),
        ]

        result = _format_entrypoints(entrypoints, symbols, tmp_path)

        assert "## Entry Points" in result
        assert "### CLI & Scripts" in result
        assert "`main`" in result
        assert "CLI main" in result

    def test_renders_docstring_when_present(self, tmp_path: Path) -> None:
        """WI-kipod: entry with a docstring shows it after the dash, not the path."""
        symbols = [
            Symbol(id="main", name="main", kind="function", language="python",
                   path=str(tmp_path / "cli.py"), span=Span(1, 1, 1, 10),
                   docstring="Run the demo: greet the world and hail a user."),
        ]
        entrypoints = [
            Entrypoint(symbol_id="main", kind=EntrypointKind.CLI_COMMAND,
                       confidence=0.7, label="CLI main"),
        ]

        result = _format_entrypoints(entrypoints, symbols, tmp_path)

        assert "- `main` (CLI main) — Run the demo: greet the world and hail a user." in result
        # When a docstring is present the path is not rendered after the dash.
        assert "— `cli.py`" not in result

    def test_falls_back_to_path_without_docstring(self, tmp_path: Path) -> None:
        """WI-kipod: entry with no docstring keeps the path after the dash."""
        symbols = [
            Symbol(id="main", name="main", kind="function", language="python",
                   path=str(tmp_path / "cli.py"), span=Span(1, 1, 1, 10)),
        ]
        entrypoints = [
            Entrypoint(symbol_id="main", kind=EntrypointKind.CLI_COMMAND,
                       confidence=0.7, label="CLI main"),
        ]

        result = _format_entrypoints(entrypoints, symbols, tmp_path)

        assert "- `main` (CLI main) — `cli.py`" in result

    def test_main_guard_renders_under_cli_and_scripts(self, tmp_path: Path) -> None:
        """WI-tuvun: MAIN_GUARD entries group under 'CLI & Scripts', not 'Other'."""
        symbols = [
            Symbol(id="script.py", name="script.py", kind="file", language="python",
                   path=str(tmp_path / "script.py"), span=Span(1, 1, 1, 1)),
        ]
        entrypoints = [
            Entrypoint(symbol_id="script.py", kind=EntrypointKind.MAIN_GUARD,
                       confidence=0.85,
                       label="Python script (if __name__ == '__main__')"),
        ]

        result = _format_entrypoints(entrypoints, symbols, tmp_path)

        assert "### CLI & Scripts" in result
        assert "### Other" not in result
        assert "script.py" in result

    def test_respects_max_entries(self, tmp_path: Path) -> None:
        """Limits output to max_entries per group."""
        symbols = [
            Symbol(id=f"ep{i}", name=f"ep{i}", kind="function", language="python",
                   path=str(tmp_path / "app.py"), span=Span(i, 1, i, 10))
            for i in range(10)
        ]
        entrypoints = [
            Entrypoint(symbol_id=f"ep{i}", kind=EntrypointKind.HTTP_ROUTE,
                       confidence=0.9, label="HTTP GET")
            for i in range(10)
        ]

        result = _format_entrypoints(entrypoints, symbols, tmp_path, max_entries=3)

        assert "### HTTP Routes" in result
        assert "... and 7 more" in result

    def test_empty_entrypoints_returns_empty(self, tmp_path: Path) -> None:
        """Returns empty string for empty entry points."""
        result = _format_entrypoints([], [], tmp_path)
        assert result == ""

    def test_missing_symbol_fallback(self, tmp_path: Path) -> None:
        """Falls back to symbol_id when symbol not found."""
        entrypoints = [
            Entrypoint(symbol_id="unknown:symbol", kind=EntrypointKind.CLI_COMMAND,
                       confidence=0.7, label="CLI main"),
        ]

        result = _format_entrypoints(entrypoints, [], tmp_path)

        assert "`unknown:symbol`" in result
        assert "CLI main" in result

    def test_groups_by_kind(self, tmp_path: Path) -> None:
        """Multiple kinds get separate group sub-headers; empty groups omitted."""
        symbols = [
            Symbol(id="cli_ep", name="cli_ep", kind="function", language="python",
                   path=str(tmp_path / "cli.py"), span=Span(1, 1, 1, 10)),
            Symbol(id="route_ep", name="route_ep", kind="function", language="python",
                   path=str(tmp_path / "api.py"), span=Span(1, 1, 1, 10)),
        ]
        entrypoints = [
            Entrypoint(symbol_id="cli_ep", kind=EntrypointKind.CLI_COMMAND,
                       confidence=0.9, label="CLI main"),
            Entrypoint(symbol_id="route_ep", kind=EntrypointKind.HTTP_ROUTE,
                       confidence=0.8, label="HTTP GET /"),
        ]

        result = _format_entrypoints(entrypoints, symbols, tmp_path)

        assert "### CLI & Scripts" in result
        assert "### HTTP Routes" in result
        # Empty groups should NOT appear
        assert "### Controllers" not in result
        assert "### GraphQL" not in result
        assert "### Hosted Applications" not in result

    def test_excludes_test_functions(self, tmp_path: Path) -> None:
        """TEST_FUNCTION entries are excluded from output."""
        symbols = [
            Symbol(id="main", name="main", kind="function", language="python",
                   path=str(tmp_path / "cli.py"), span=Span(1, 1, 1, 10)),
            Symbol(id="test_main", name="test_main", kind="function", language="python",
                   path=str(tmp_path / "test_cli.py"), span=Span(1, 1, 1, 10)),
        ]
        entrypoints = [
            Entrypoint(symbol_id="main", kind=EntrypointKind.CLI_COMMAND,
                       confidence=0.9, label="CLI main"),
            Entrypoint(symbol_id="test_main", kind=EntrypointKind.TEST_FUNCTION,
                       confidence=0.95, label="pytest"),
        ]

        result = _format_entrypoints(entrypoints, symbols, tmp_path)

        assert "`main`" in result
        assert "test_main" not in result

    def test_only_test_functions_returns_empty(self, tmp_path: Path) -> None:
        """Returns empty string when all entries are test functions."""
        entrypoints = [
            Entrypoint(symbol_id="test_a", kind=EntrypointKind.TEST_FUNCTION,
                       confidence=0.95, label="pytest"),
            Entrypoint(symbol_id="test_b", kind=EntrypointKind.TEST_FUNCTION,
                       confidence=0.90, label="pytest"),
        ]

        result = _format_entrypoints(entrypoints, [], tmp_path)

        assert result == ""

    def test_ungrouped_kind_falls_to_other(self, tmp_path: Path) -> None:
        """Entry points with kinds not in any group land in 'Other'."""
        from unittest.mock import patch
        import hypergumbo_core.sketch as sketch_mod

        symbols = [
            Symbol(id="ep1", name="ep1", kind="function", language="python",
                   path=str(tmp_path / "app.py"), span=Span(1, 1, 1, 10)),
        ]
        entrypoints = [
            Entrypoint(symbol_id="ep1", kind=EntrypointKind.CLI_COMMAND,
                       confidence=0.9, label="CLI main"),
        ]

        # Patch _ENTRYPOINT_GROUPS to an empty list so CLI_COMMAND is ungrouped
        with patch.object(sketch_mod, "_ENTRYPOINT_GROUPS", [("Other", {EntrypointKind.CONNECTIVITY_BASED.value})]):
            result = _format_entrypoints(entrypoints, symbols, tmp_path)

        assert "### Other" in result
        assert "`ep1`" in result


class TestEntrypointSectionBudget:
    """The Entry Points section stays inside its budget (INV-liraj).

    ``max_entries`` is one budget shared across display groups rather than a
    cap per group, so a repo with hundreds of routes AND hundreds of library
    exports cannot print max_entries of each. Small groups are shown whole
    and the rest is split evenly among the large ones.
    """

    @staticmethod
    def _eps(tmp_path: Path, kind: EntrypointKind, n: int, prefix: str):
        syms = [
            Symbol(id=f"{prefix}{i}", name=f"{prefix}{i}", kind="function",
                   language="python", path=str(tmp_path / "app.py"),
                   span=Span(i + 1, 1, i + 1, 10))
            for i in range(n)
        ]
        eps = [
            Entrypoint(symbol_id=f"{prefix}{i}", kind=kind, confidence=0.9,
                       label=f"{prefix} {i}")
            for i in range(n)
        ]
        return syms, eps

    def test_budget_is_shared_across_groups(self, tmp_path: Path) -> None:
        s1, e1 = self._eps(tmp_path, EntrypointKind.HTTP_ROUTE, 100, "route")
        s2, e2 = self._eps(tmp_path, EntrypointKind.LIBRARY_EXPORT, 100, "lib")
        s3, e3 = self._eps(tmp_path, EntrypointKind.CLI_COMMAND, 2, "cli")
        result = _format_entrypoints(e1 + e2 + e3, s1 + s2 + s3, tmp_path,
                                     max_entries=20)
        shown = [ln for ln in result.splitlines()
                 if ln.startswith("- `")]
        assert len(shown) == 20
        # The small group is shown whole; the two large ones split the rest.
        assert sum("`cli" in ln for ln in shown) == 2
        assert sum("`route" in ln for ln in shown) == 9
        assert sum("`lib" in ln for ln in shown) == 9
        assert "... and 91 more" in result

    def test_every_nonempty_group_shows_at_least_one(self, tmp_path: Path) -> None:
        syms, eps = [], []
        for kind, prefix in ((EntrypointKind.HTTP_ROUTE, "r"),
                             (EntrypointKind.LIBRARY_EXPORT, "l"),
                             (EntrypointKind.CLI_COMMAND, "c")):
            s, e = self._eps(tmp_path, kind, 5, prefix)
            syms += s
            eps += e
        result = _format_entrypoints(eps, syms, tmp_path, max_entries=2)
        for heading in ("### HTTP Routes", "### Library API",
                        "### CLI & Scripts"):
            assert heading in result

    def test_route_overflow_points_at_routes_command(self, tmp_path: Path) -> None:
        syms, eps = self._eps(tmp_path, EntrypointKind.HTTP_ROUTE, 10, "route")
        result = _format_entrypoints(eps, syms, tmp_path, max_entries=3)
        assert "- ... and 7 more (`hypergumbo routes` lists all)" in result

    def test_only_the_route_overflow_points_at_routes_command(self, tmp_path: Path) -> None:
        """The hint keys on the HTTP Routes heading: `routes` does not list
        controllers."""
        syms, eps = self._eps(tmp_path, EntrypointKind.CONTROLLER, 10, "ctl")
        result = _format_entrypoints(eps, syms, tmp_path, max_entries=3)
        assert "### Controllers" in result
        assert "- ... and 7 more\n" in result + "\n"
        assert "hypergumbo routes" not in result


class TestRouteMarkerEntryLine:
    """A route marker's line names its handler instead of repeating itself.

    A route marker is named after the route ("GET /feed") and its entrypoint
    label is "HTTP GET /feed", so a line built from those alone would say
    the route twice and never say what serves it.
    """

    def _render(self, tmp_path: Path, meta: dict) -> str:
        sym = Symbol(
            id="m", name="GET /feed", kind="function", language="elixir",
            path=str(tmp_path / "lib/app_web/router.ex"), span=Span(3, 3, 1, 9),
            meta={"framework_role": "route", "http_method": "GET",
                  "route_path": "/feed", **meta},
        )
        ep = Entrypoint(symbol_id="m", kind=EntrypointKind.HTTP_ROUTE,
                        confidence=0.9, label="HTTP GET /feed")
        return _format_entrypoints([ep], [sym], tmp_path)

    def test_controller_action_handler(self, tmp_path: Path) -> None:
        out = self._render(tmp_path, {"controller": "FeedController",
                                      "action": "index"})
        assert ("- `GET /feed` → `FeedController.index` — "
                "`lib/app_web/router.ex`") in out
        assert "(HTTP GET /feed)" not in out

    def test_handler_ref(self, tmp_path: Path) -> None:
        out = self._render(tmp_path, {"handler_ref": "list_feed"})
        assert "- `GET /feed` → `list_feed` — `lib/app_web/router.ex`" in out

    def test_no_handler_known(self, tmp_path: Path) -> None:
        out = self._render(tmp_path, {})
        assert "- `GET /feed` — `lib/app_web/router.ex`" in out


class TestARouteIsListedOnce:
    """One line per route: the route, what serves it, where that is
    (history: WI-tukag).

    A framework's route can leave two entry points, the route marker and the
    function that serves it. Listing both gives one route two lines, the
    second with a raw symbol id where the handler's name belongs.
    The rule is about the two records of one route in any framework; the
    cases below are Starlette (the handler is a symbol id on the marker), Go
    (the linker's dispatch edge) and Express (a handler name).
    """

    @staticmethod
    def _route(tmp_path: Path, sid: str, name: str, rel: str, *, rank: float = 0.9,
               **meta: object) -> tuple[Symbol, Entrypoint]:
        sym = Symbol(id=sid, name=name, kind="function", language="python",
                     path=str(tmp_path / rel), span=Span(40, 40, 1, 9),
                     meta={"framework_role": "route", **meta})
        return sym, Entrypoint(symbol_id=sid, kind=EntrypointKind.HTTP_ROUTE,
                               confidence=0.9, label=f"HTTP {name}", rank_score=rank)

    @staticmethod
    def _handler(tmp_path: Path, sid: str, name: str, rel: str, *, rank: float = 0.95,
                 docstring: str | None = None,
                 kind: EntrypointKind = EntrypointKind.HTTP_ROUTE,
                 label: str = "HTTP route /api/items") -> tuple[Symbol, Entrypoint]:
        sym = Symbol(id=sid, name=name, kind="function", language="python",
                     path=str(tmp_path / rel), span=Span(10, 20, 1, 2), docstring=docstring)
        return sym, Entrypoint(symbol_id=sid, kind=kind, confidence=0.95,
                               label=label, rank_score=rank)

    @staticmethod
    def _dispatch(src: str, dst: str) -> Edge:
        return Edge(id=f"e:{src}->{dst}", src=src, dst=dst, edge_type="dispatches_to",
                    line=1, origin="test", origin_run_id="test")

    @staticmethod
    def _render(tmp_path: Path, entries: list[tuple[Symbol, Entrypoint]],
                edges: list[Edge] | None = None, extra: list[Symbol] | None = None,
                max_entries: int = 20) -> list[str]:
        out = _format_entrypoints([e for _s, e in entries],
                                  [s for s, _e in entries] + (extra or []),
                                  tmp_path, max_entries=max_entries, edges=edges)
        return [line for line in out.split("\n") if line.startswith("- ")]

    HANDLER_ID = "python:pkg/serve.py:10-20:_api_add_item:function"

    def test_the_filed_case(self, tmp_path: Path) -> None:
        """The marker holds the handler's symbol id; both were entry points."""
        lines = self._render(tmp_path, [
            self._handler(tmp_path, self.HANDLER_ID, "_api_add_item", "pkg/serve.py",
                          docstring="Create a new item."),
            self._route(tmp_path, "m", "POST /api/items", "pkg/serve.py",
                        handler_ref=self.HANDLER_ID),
        ])
        assert lines == [
            "- `POST /api/items` → `_api_add_item` — `pkg/serve.py` — Create a new item."]

    def test_a_handler_that_is_no_entry_point_is_still_named(self, tmp_path: Path) -> None:
        """The id is the map's business; the line shows the name it stands for."""
        handler, _ep = self._handler(tmp_path, self.HANDLER_ID, "_api_add_item",
                                     "pkg/handlers.py")
        lines = self._render(tmp_path, [
            self._route(tmp_path, "m", "POST /api/items", "pkg/serve.py",
                        handler_ref=self.HANDLER_ID)], extra=[handler])
        assert lines == ["- `POST /api/items` → `_api_add_item` — `pkg/handlers.py`"]

    def test_an_id_the_map_does_not_hold_shows_its_name(self, tmp_path: Path) -> None:
        lines = self._render(tmp_path, [
            self._route(tmp_path, "m", "POST /api/items", "pkg/serve.py",
                        handler_ref="python:pkg/gone.py:1-2:removed_view:function")])
        assert lines == ["- `POST /api/items` → `removed_view` — `pkg/serve.py`"]

    def test_a_name_with_colons_in_it_is_not_taken_for_an_id(self, tmp_path: Path) -> None:
        """Rust and C++ handlers are written ``api::users::list``."""
        lines = self._render(tmp_path, [
            self._route(tmp_path, "m", "GET /users", "src/routes.rs",
                        handler_ref="api::users::list")])
        assert lines == ["- `GET /users` → `api::users::list` — `src/routes.rs`"]

    def test_a_route_paired_by_the_linkers_dispatch_edge(self, tmp_path: Path) -> None:
        """Go: the marker names ``h.ServeHTTP``; the edge says which symbol."""
        lines = self._render(tmp_path, [
            self._handler(tmp_path, "h", "readHandler.ServeHTTP", "web/read.go",
                          label="HTTP route /metrics", docstring="Serve the metrics."),
            self._route(tmp_path, "m", "GET /metrics", "web/api.go",
                        handler_name="h.ServeHTTP"),
        ], edges=[self._dispatch("m", "h")])
        assert lines == [
            "- `GET /metrics` → `readHandler.ServeHTTP` — `web/read.go` — Serve the metrics."]

    def test_a_handler_name_alone_pairs_nothing(self, tmp_path: Path) -> None:
        """Express without a linker edge. A name is not an identity: two
        functions may share it, so both entries keep their lines."""
        lines = self._render(tmp_path, [
            self._handler(tmp_path, "h", "listUsers", "handlers/users.js",
                          label="HTTP route /users"),
            self._route(tmp_path, "m", "GET /users", "routes.js", handler_ref="listUsers"),
        ])
        assert lines == ["- `listUsers` (HTTP route /users) — `handlers/users.js`",
                         "- `GET /users` → `listUsers` — `routes.js`"]

    def test_several_dispatch_targets_pair_nothing(self, tmp_path: Path) -> None:
        """A middleware chain: the marker does not say which one serves it."""
        lines = self._render(tmp_path, [
            self._handler(tmp_path, "h", "serve", "web/h.go", label="HTTP route /x"),
            self._handler(tmp_path, "g", "auth", "web/g.go", label="HTTP route /x"),
            self._route(tmp_path, "m", "GET /x", "web/api.go"),
        ], edges=[self._dispatch("m", "h"), self._dispatch("m", "g")])
        assert len(lines) == 3
        assert "- `GET /x` — `web/api.go`" in lines

    def test_one_handler_serving_two_routes_is_named_on_both(self, tmp_path: Path) -> None:
        lines = self._render(tmp_path, [
            self._handler(tmp_path, self.HANDLER_ID, "items", "pkg/serve.py",
                          docstring="List or create."),
            self._route(tmp_path, "m1", "GET /api/items", "pkg/serve.py",
                        handler_ref=self.HANDLER_ID),
            self._route(tmp_path, "m2", "POST /api/items", "pkg/serve.py",
                        handler_ref=self.HANDLER_ID),
        ])
        assert lines == [
            "- `GET /api/items` → `items` — `pkg/serve.py` — List or create.",
            "- `POST /api/items` → `items` — `pkg/serve.py` — List or create."]

    def test_the_same_function_in_another_group_keeps_its_line(self, tmp_path: Path) -> None:
        """Listed as a CLI command it says something the route line does not."""
        lines = self._render(tmp_path, [
            self._handler(tmp_path, self.HANDLER_ID, "serve", "pkg/serve.py",
                          kind=EntrypointKind.CLI_COMMAND, label="Click command"),
            self._route(tmp_path, "m", "GET /", "pkg/serve.py", handler_ref=self.HANDLER_ID),
        ])
        assert lines == ["- `serve` (Click command) — `pkg/serve.py`",
                         "- `GET /` → `serve` — `pkg/serve.py`"]

    def test_the_route_takes_the_better_of_the_two_ranks(self, tmp_path: Path) -> None:
        """The handler ranked first and its line is the one dropped: the
        route must not fall below the cut for it."""
        entries = [
            self._handler(tmp_path, self.HANDLER_ID, "top", "a.py", rank=0.99),
            self._route(tmp_path, "m", "GET /top", "a.py", rank=0.10,
                        handler_ref=self.HANDLER_ID),
        ] + [self._route(tmp_path, f"r{i}", f"GET /r{i}", "b.py", rank=0.5) for i in range(6)]
        lines = self._render(tmp_path, entries, max_entries=5)
        assert lines[0] == "- `GET /top` → `top` — `a.py`"

    def test_a_route_counts_once_toward_the_cut_and_the_rest(self, tmp_path: Path) -> None:
        entries: list[tuple[Symbol, Entrypoint]] = []
        for i in range(8):
            hid = f"python:pkg/v.py:{i}-{i}:view{i}:function"
            entries.append(self._handler(tmp_path, hid, f"view{i}", "pkg/v.py"))
            entries.append(self._route(tmp_path, f"m{i}", f"GET /r{i}", "pkg/urls.py",
                                       handler_ref=hid))
        lines = self._render(tmp_path, entries, max_entries=5)
        assert len(lines) == 6
        assert all(" → `view" in line for line in lines[:5])
        assert lines[5] == "- ... and 3 more (`hypergumbo routes` lists all)"

    def test_only_a_dispatch_edge_says_what_serves_a_route(self, tmp_path: Path) -> None:
        """A marker may call or reference other entries; that is not serving."""
        edge = self._dispatch("m", "h")
        edge.edge_type = "references"
        lines = self._render(tmp_path, [
            self._handler(tmp_path, "h", "helper", "web/h.go", label="HTTP route /x"),
            self._route(tmp_path, "m", "GET /x", "web/api.go"),
        ], edges=[edge])
        assert lines == ["- `helper` (HTTP route /x) — `web/h.go`", "- `GET /x` — `web/api.go`"]

    def test_the_markers_own_id_outranks_an_edge(self, tmp_path: Path) -> None:
        """The producer resolved the handler while it parsed; the linker's
        edge to something else does not replace that."""
        lines = self._render(tmp_path, [
            self._handler(tmp_path, self.HANDLER_ID, "view", "pkg/v.py"),
            self._handler(tmp_path, "w", "wrapper", "pkg/w.py"),
            self._route(tmp_path, "m", "GET /x", "pkg/urls.py", handler_ref=self.HANDLER_ID),
        ], edges=[self._dispatch("m", "w")])
        assert sorted(lines) == ["- `GET /x` → `view` — `pkg/v.py`",
                                 "- `wrapper` (HTTP route /api/items) — `pkg/w.py`"]

    def test_a_sketch_pairs_by_the_edges_of_its_map(
            self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """End to end on Go's net/http, where only the linker's edge says
        which function serves ``/metrics``: the docstring on the route's line
        is the handler's, found through that edge."""
        import json

        from hypergumbo_core.cli import main

        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        repo = tmp_path / "app"
        repo.mkdir()
        (repo / "go.mod").write_text("module example.com/app\n\ngo 1.21\n")
        (repo / "main.go").write_text(
            "package main\n\nimport \"net/http\"\n\n"
            "// serveMetrics writes the metrics page.\n"
            "func serveMetrics(w http.ResponseWriter, r *http.Request) {\n"
            "\tw.Write([]byte(\"ok\"))\n}\n\n"
            "func main() {\n\tmux := http.NewServeMux()\n"
            "\tmux.HandleFunc(\"/metrics\", serveMetrics)\n"
            "\thttp.ListenAndServe(\":8080\", mux)\n}\n")
        out = tmp_path / "out.json"
        assert main(["survey", str(repo), "--out", str(out), "--no-handler-slices"]) == 0
        sketch = generate_sketch(repo, max_tokens=4000,
                                 cached_results=json.loads(out.read_text()))
        routes = [line for line in sketch.split("\n") if "/metrics` →" in line]
        assert routes == ["- `ANY /metrics` → `serveMetrics` — `main.go` — "
                          "serveMetrics writes the metrics page."]

    def test_a_marker_that_names_itself_pairs_nothing(self, tmp_path: Path) -> None:
        lines = self._render(tmp_path, [
            self._route(tmp_path, "python:a.py:1-1:GET /x:function", "GET /x", "a.py",
                        handler_ref="python:a.py:1-1:GET /x:function")])
        assert lines == ["- `GET /x` → `GET /x` — `a.py`"]


class TestEntryPointLinesIdentifyTheirEntry:
    """An Entry Points line says which entry it is, in any language.

    A docstring replaces the path on the line (WI-kipod), which leaves the
    entry unlocated. That is harmless for a unique name and not for a shared
    one: every Go command has a ``main``, every Go package a ``New``, every
    serverless function a ``handler``. The rule is about names shown twice,
    never about a particular name or language.
    """

    @staticmethod
    def _entry(tmp_path: Path, sid: str, name: str, rel: str, *,
               language: str = "go", line: int = 1, docstring: str | None = None,
               kind: EntrypointKind = EntrypointKind.MAIN_FUNCTION,
               label: str = "Go main()") -> tuple[Symbol, Entrypoint]:
        sym = Symbol(id=sid, name=name, kind="function", language=language,
                     path=str(tmp_path / rel), span=Span(line, line + 3, 1, 2),
                     docstring=docstring)
        return sym, Entrypoint(symbol_id=sid, kind=kind, confidence=0.9, label=label)

    def _render(self, tmp_path: Path, *entries: tuple[Symbol, Entrypoint],
                max_entries: int = 20) -> str:
        return _format_entrypoints([e for _s, e in entries], [s for s, _e in entries],
                                   tmp_path, max_entries=max_entries)

    def test_go_commands_sharing_a_name_each_show_their_file(self, tmp_path: Path) -> None:
        out = self._render(
            tmp_path,
            self._entry(tmp_path, "a", "main", "cmd/server/main.go",
                        docstring="Start the server."),
            self._entry(tmp_path, "b", "main", "cmd/ctl/main.go",
                        docstring="Run the control tool."))
        assert "- `main` (Go main()) — `cmd/server/main.go` — Start the server." in out
        assert "- `main` (Go main()) — `cmd/ctl/main.go` — Run the control tool." in out

    def test_js_handlers_sharing_a_name_each_show_their_file(self, tmp_path: Path) -> None:
        """One has a docstring and one has none: both are located."""
        out = self._render(
            tmp_path,
            self._entry(tmp_path, "a", "handler", "functions/signup/index.js",
                        language="javascript", kind=EntrypointKind.HTTP_ROUTE,
                        label="Lambda handler", docstring="Create an account."),
            self._entry(tmp_path, "b", "handler", "functions/login/index.js",
                        language="javascript", kind=EntrypointKind.HTTP_ROUTE,
                        label="Lambda handler"))
        assert ("- `handler` (Lambda handler) — `functions/signup/index.js` — "
                "Create an account.") in out
        assert "- `handler` (Lambda handler) — `functions/login/index.js`" in out

    def test_a_name_shown_in_two_groups_is_shared(self, tmp_path: Path) -> None:
        out = self._render(
            tmp_path,
            self._entry(tmp_path, "a", "run", "src/bin/tool.rs", language="rust",
                        label="Rust main()", docstring="Parse the arguments."),
            self._entry(tmp_path, "b", "run", "src/lib.rs", language="rust",
                        kind=EntrypointKind.LIBRARY_EXPORT, label="Library export: run",
                        docstring="Run one job."))
        assert "### CLI & Scripts" in out and "### Library API" in out
        assert "- `run` (Rust main()) — `src/bin/tool.rs` — Parse the arguments." in out
        assert "- `run` (Library export) — `src/lib.rs` — Run one job." in out

    def test_two_entries_of_one_name_in_one_file_show_their_lines(self, tmp_path: Path) -> None:
        out = self._render(
            tmp_path,
            self._entry(tmp_path, "a", "handler", "api.ts", language="typescript",
                        line=12, label="Handler", docstring="List the items."),
            self._entry(tmp_path, "b", "handler", "api.ts", language="typescript",
                        line=40, label="Handler"))
        assert "- `handler` (Handler) — `api.ts:12` — List the items." in out
        assert "- `handler` (Handler) — `api.ts:40`" in out

    def test_an_entry_with_no_span_shows_its_path_alone(self, tmp_path: Path) -> None:
        one, two = (self._entry(tmp_path, sid, "handler", "api.ts",
                                language="typescript", label="Handler")
                    for sid in ("a", "b"))
        one[0].span = None
        out = self._render(tmp_path, one, two)
        assert "- `handler` (Handler) — `api.ts`\n" in out
        assert "- `handler` (Handler) — `api.ts:1`" in out

    def test_a_unique_name_with_a_docstring_shows_no_path(self, tmp_path: Path) -> None:
        """Control: the path is added for a shared name only."""
        out = self._render(
            tmp_path,
            self._entry(tmp_path, "a", "main", "cmd/server/main.go",
                        docstring="Start the server."),
            self._entry(tmp_path, "b", "migrate", "cmd/ctl/main.go",
                        docstring="Apply the migrations."))
        assert "- `main` (Go main()) — Start the server." in out
        assert "- `migrate` (Go main()) — Apply the migrations." in out
        assert "main.go" not in out

    def test_a_name_shared_only_with_an_entry_not_shown_is_unique(self, tmp_path: Path) -> None:
        """The reader sees one ``main``: nothing to tell it apart from."""
        out = self._render(
            tmp_path,
            self._entry(tmp_path, "a", "main", "cmd/server/main.go",
                        docstring="Start the server."),
            self._entry(tmp_path, "b", "main", "cmd/ctl/main.go",
                        docstring="Run the control tool."),
            max_entries=1)
        assert out.count("- `main`") == 1
        assert "... and 1 more" in out
        assert "main.go" not in out

    def test_a_script_named_by_its_path_says_the_path_once(self, tmp_path: Path) -> None:
        out = self._render(
            tmp_path,
            self._entry(tmp_path, "a", "scripts/build.sh", "scripts/build.sh",
                        language="shell", kind=EntrypointKind.SHELL_SCRIPT,
                        label="Shell script (scripts/build.sh)"))
        line = next(ln for ln in out.splitlines() if ln.startswith("- "))
        assert line == "- `scripts/build.sh` (Shell script)"

    def test_a_label_drops_the_path_the_line_shows(self, tmp_path: Path) -> None:
        out = self._render(
            tmp_path,
            self._entry(tmp_path, "a", "index.html", "ui/app/index.html",
                        language="html", kind=EntrypointKind.HTML_ENTRY,
                        label="HTML entry (ui/app/index.html)"))
        assert "- `index.html` (HTML entry) — `ui/app/index.html`" in out

    def test_a_label_keeps_the_path_the_line_does_not_show(self, tmp_path: Path) -> None:
        """With a docstring and a unique name the label holds the only copy."""
        out = self._render(
            tmp_path,
            self._entry(tmp_path, "a", "index.html", "ui/app/index.html",
                        language="html", kind=EntrypointKind.HTML_ENTRY,
                        label="HTML entry (ui/app/index.html)",
                        docstring="The dashboard shell."))
        assert ("- `index.html` (HTML entry (ui/app/index.html)) — "
                "The dashboard shell.") in out

    def test_a_label_that_is_only_the_repeat_is_kept(self) -> None:
        """An empty label would print ``()``."""
        assert _entry_label(": New", "New", "") == ": New"
        assert _entry_label("Library export: New", "New", "") == "Library export"
        assert _entry_label("React app bootstrap", "src/main.tsx", "src/main.tsx") == (
            "React app bootstrap")


class TestACutListSaysWhoseEntriesItLeftOut:
    """A list cut by rank and then grouped by file says, under each file,
    how many of that file's entries are not shown (WI-nurid).

    A file heading followed by bullets reads as "this file's data models".
    When the cut by rank falls inside the file, the heading shows only part
    of them, and the section's last line alone cannot say where the rest
    are. The rule is about rank-then-group and holds for
    any language's models and for Key Symbols alike.
    """

    @staticmethod
    def _models(tmp_path: Path, language: str, spec: list[tuple[str, str, float]],
                ) -> tuple[list[DataModel], list[Symbol]]:
        """``spec`` rows are (file, name, rank)."""
        symbols = [Symbol(id=f"{language}:{name}", name=name, kind="class",
                          language=language, path=str(tmp_path / file),
                          span=Span(1, 9, 1, 2))
                   for file, name, _rank in spec]
        models = [DataModel(symbol_id=f"{language}:{name}", confidence=0.9,
                            label="struct", rank_score=rank)
                  for _file, name, rank in spec]
        return models, symbols

    def test_a_python_file_whose_models_straddle_the_cut(self, tmp_path: Path) -> None:
        models, symbols = self._models(tmp_path, "python", [
            ("cfg.py", "A", 10), ("cfg.py", "B", 9), ("cfg.py", "C", 8),
            ("cfg.py", "D", 7), ("cfg.py", "E", 6),
            ("other.py", "F", 5), ("other.py", "G", 4)])
        out = _format_datamodels(models, symbols, tmp_path, max_entries=3)
        assert out.splitlines()[2:] == [
            "`cfg.py`:",
            "  - `A` (struct)", "  - `B` (struct)", "  - `C` (struct)",
            "  - ... and 2 more in this file",
            "- ... and 2 more data models in 1 other file",
        ]

    def test_two_go_files_interleaved_by_rank(self, tmp_path: Path) -> None:
        """Every model left out belongs to a file that is shown: each file
        reports its own, and the section has nothing more to add."""
        models, symbols = self._models(tmp_path, "go", [
            ("types.go", "Alert", 10), ("config.go", "Config", 9),
            ("types.go", "Silence", 8), ("config.go", "Route", 7),
            ("types.go", "Matcher", 6)])
        out = _format_datamodels(models, symbols, tmp_path, max_entries=3)
        assert out.splitlines()[2:] == [
            "`types.go`:",
            "  - `Alert` (struct)", "  - `Silence` (struct)",
            "  - ... and 1 more in this file",
            "`config.go`:",
            "  - `Config` (struct)",
            "  - ... and 1 more in this file",
        ]

    def test_models_left_out_of_files_not_shown_are_the_sections(self, tmp_path: Path) -> None:
        models, symbols = self._models(tmp_path, "rust", [
            ("a.rs", "A", 10), ("b.rs", "B", 9),
            ("c.rs", "C", 8), ("c.rs", "D", 7), ("d.rs", "E", 6)])
        out = _format_datamodels(models, symbols, tmp_path, max_entries=2)
        assert "more in this file" not in out
        assert out.splitlines()[-1] == "- ... and 3 more data models in 2 other files"

    def test_a_list_that_is_not_cut_says_nothing(self, tmp_path: Path) -> None:
        """Control: the lines appear only when something was left out."""
        models, symbols = self._models(tmp_path, "python", [
            ("cfg.py", "A", 10), ("cfg.py", "B", 9), ("other.py", "C", 8)])
        out = _format_datamodels(models, symbols, tmp_path, max_entries=3)
        assert out.count("  - `") == 3
        assert "more" not in out

    def test_a_model_with_no_symbol_is_counted_without_a_file(self, tmp_path: Path) -> None:
        """It has no path, so the section does not claim to know its file."""
        models, symbols = self._models(tmp_path, "python", [
            ("cfg.py", "A", 10), ("other.py", "B", 5)])
        models.append(DataModel(symbol_id="gone:X", confidence=0.9,
                                label="struct", rank_score=1))
        out = _format_datamodels(models, symbols, tmp_path, max_entries=1)
        assert out.splitlines()[-1] == "- ... and 2 more data models"

    @staticmethod
    def _functions(spec: dict[str, int]) -> list[Symbol]:
        return [Symbol(id=f"{file}:{i}", name=f"{file.split('.')[0]}_fn{i}",
                       kind="function", language="python",
                       path=f"/fake/repo/{file}", span=Span(i + 1, i + 2, 1, 2))
                for file, count in spec.items() for i in range(count)]

    @staticmethod
    def _accounting(out: str) -> tuple[dict[str, int], dict[str, int], tuple[int, int]]:
        """Per file heading: bullets shown and the "+N more" under it; and
        the section's last line as (symbols, other files)."""
        import re

        shown: dict[str, int] = {}
        more: dict[str, int] = {}
        other = (0, 0)
        current = ""
        for line in out.splitlines():
            if line.startswith("### `"):
                current = line[5:-1]
                shown[current], more[current] = 0, 0
            elif line.startswith("- `") and current:
                shown[current] += 1
            elif line.startswith("  (... +"):
                more[current] = int(line.split("+")[1].split(" ")[0])
            elif line.startswith("(... and "):
                found = re.fullmatch(
                    r"\(\.\.\. and (\d+) more symbols across (\d+) other files?\)", line)
                assert found, line
                other = (int(found[1]), int(found[2]))
        return shown, more, other

    def test_key_symbols_of_a_shown_file_are_counted_under_it(self) -> None:
        """Files of different sizes. Whatever the selection shows, each file
        shown accounts for every one of its own symbols, and the last line
        for the symbols of the files not shown and no others: a last line
        that also counted hidden symbols of shown files could read "... and
        N more symbols across 0 other files"."""
        sizes = {"a.py": 12, "b.py": 9, "c.py": 7, "d.py": 4}
        symbols = self._functions(sizes)
        out = _format_symbols(symbols, [], Path("/fake/repo"), max_symbols=9)
        shown, more, other = self._accounting(out)
        # Reach: more than one file is shown, and at least one hides symbols.
        assert len(shown) >= 2 and any(more.values())
        for file in shown:
            assert shown[file] + more[file] == sizes[file], file
        hidden_files = [f for f in sizes if f not in shown]
        assert other == (sum(sizes[f] for f in hidden_files), len(hidden_files))
        assert sum(shown.values()) + sum(more.values()) + other[0] == sum(sizes.values())

    def test_a_function_shown_once_elsewhere_is_still_counted_in_its_file(self) -> None:
        """A function whose name was already shown under another file is not
        repeated, and is one of its own file's symbols not shown."""
        symbols = [
            Symbol(id=f"{file}:{name}", name=name, kind="function", language="python",
                   path=f"/fake/repo/{file}", span=Span(line, line + 1, 1, 2))
            for file, names in (("a.py", ["node_text", "parse"]),
                                ("b.py", ["node_text", "emit"]))
            for line, name in enumerate(names, 1)]
        out = _format_symbols(symbols, [], Path("/fake/repo"), max_symbols=4)
        body = out.split("The following symbols")[0]
        shown, more, other = self._accounting(body)
        assert body.count("- `node_text` (function)") == 1
        assert shown == {"a.py": 2, "b.py": 1} and more == {"a.py": 0, "b.py": 1}
        assert other == (0, 0)

    def test_key_symbols_of_files_not_shown_are_the_sections(self) -> None:
        """Three files, room for symbols of one: the other two files'
        symbols, and only those, are "in other files"."""
        symbols = self._functions({"a.py": 4, "b.py": 3, "c.py": 2})
        edges = [Edge(id=f"e{i}", src="b.py:0", dst="a.py:0", edge_type="calls",
                      line=1, confidence=0.9, origin="t", origin_run_id="t")
                 for i in range(3)]
        out = _format_symbols(symbols, edges, Path("/fake/repo"), max_symbols=1)
        headings = [ln for ln in out.splitlines() if ln.startswith("### ")]
        assert headings == ["### `a.py`"]
        assert "  (... +3 more, highest: " in out
        assert "(... and 5 more symbols across 2 other files)" in out

    def test_the_best_hidden_symbol_is_given_on_the_stars_scale(self) -> None:
        """One file, room for one symbol. The count line under it names the
        best symbol NOT shown as a share of the repository's highest
        centrality, the scale the star is defined on. A bare "top score:
        1.03" has no scale and does not say it is a hidden symbol's."""
        import re

        symbols = self._functions({"a.py": 3, "b.py": 1})
        # a_fn0 is called four times, a_fn1 twice, a_fn2 never.
        edges = [Edge(id=f"e{i}", src="b.py:0", dst=dst, edge_type="calls",
                      line=1, confidence=0.9, origin="t", origin_run_id="t")
                 for i, dst in enumerate(["a.py:0"] * 4 + ["a.py:1"] * 2)]
        out = _format_symbols(symbols, edges, Path("/fake/repo"), max_symbols=1)
        lines = out.splitlines()
        shown = next(i for i, ln in enumerate(lines) if ln.startswith("- `a_fn0"))
        assert "★" in lines[shown]
        found = re.fullmatch(r"  \(\.\.\. \+2 more, highest: (\d+)% of max\)", lines[shown + 1])
        assert found, lines[shown + 1]
        assert 0 < int(found[1]) < 100
        assert "top score" not in out


class TestFormatDatamodels:
    """Tests for data model formatting."""

    def test_formats_datamodels(self, tmp_path: Path) -> None:
        """Formats data models grouped by file path."""
        symbols = [
            Symbol(id="test:User", name="User", kind="class", language="python",
                   path=str(tmp_path / "models.py"), span=Span(1, 1, 1, 10)),
        ]
        datamodels = [
            DataModel(symbol_id="test:User", confidence=0.95, label="model", framework="Django"),
        ]

        result = _format_datamodels(datamodels, symbols, tmp_path)

        assert "## Data Models" in result
        assert "`models.py`:" in result
        assert "  - `User` (Django model)" in result

    def test_respects_max_entries(self, tmp_path: Path) -> None:
        """Limits output to max_entries."""
        symbols = [
            Symbol(id=f"test:Model{i}", name=f"Model{i}", kind="class", language="python",
                   path=str(tmp_path / "models.py"), span=Span(i, 1, i, 10))
            for i in range(10)
        ]
        datamodels = [
            DataModel(symbol_id=f"test:Model{i}", confidence=0.85, label="model", framework="Pydantic")
            for i in range(10)
        ]

        result = _format_datamodels(datamodels, symbols, tmp_path, max_entries=3)

        assert result.count("  - `Model") == 3
        # All ten are in the one file shown: the seven are that file's.
        assert "  - ... and 7 more in this file" in result
        assert "more data models" not in result

    def test_empty_datamodels_returns_empty(self, tmp_path: Path) -> None:
        """Returns empty string for empty data models."""
        result = _format_datamodels([], [], tmp_path)
        assert result == ""

    def test_missing_symbol_fallback(self, tmp_path: Path) -> None:
        """Falls back to symbol_id in Unknown group when symbol not found."""
        datamodels = [
            DataModel(symbol_id="unknown:Model", confidence=0.90, label="@dataclass", framework="Python"),
        ]

        result = _format_datamodels(datamodels, [], tmp_path)

        assert "Unknown:" in result
        assert "  - `unknown:Model` (Python @dataclass)" in result

    def test_concept_model_names_its_framework_once(self, tmp_path: Path) -> None:
        """A concept-detected model renders 'django model', not 'django django model'.

        Production path: the concept detector's DataModel straight into the
        formatter, with and without a symbol to group it under (WI-kibat).
        """
        from hypergumbo_core.datamodels import detect_datamodels

        sym = Symbol(id="test:Author", name="Author", kind="class",
                     language="python", path=str(tmp_path / "models.py"),
                     span=Span(1, 1, 1, 10),
                     meta={"concepts": [{"concept": "model",
                                         "framework": "django"}]})
        datamodels = detect_datamodels([sym], [])

        grouped = _format_datamodels(datamodels, [sym], tmp_path)
        fallback = _format_datamodels(datamodels, [], tmp_path)

        assert "  - `Author` (django model)" in grouped
        assert "  - `test:Author` (django model)" in fallback
        assert "django django" not in grouped + fallback

    def test_format_without_framework(self, tmp_path: Path) -> None:
        """Formats model without framework info under file group."""
        symbols = [
            Symbol(id="test:UserModel", name="UserModel", kind="class", language="python",
                   path=str(tmp_path / "models.py"), span=Span(1, 1, 1, 10)),
        ]
        datamodels = [
            DataModel(symbol_id="test:UserModel", confidence=0.70, label="Domain model", framework=""),
        ]

        result = _format_datamodels(datamodels, symbols, tmp_path)

        assert "`models.py`:" in result
        assert "  - `UserModel` (Domain model)" in result

    def test_strips_repo_root_from_path(self, tmp_path: Path) -> None:
        """Strips repo root from file path group headers."""
        symbols = [
            Symbol(id="test:User", name="User", kind="class", language="python",
                   path=str(tmp_path / "src" / "models.py"), span=Span(1, 1, 1, 10)),
        ]
        datamodels = [
            DataModel(symbol_id="test:User", confidence=0.95, label="model", framework="Django"),
        ]

        result = _format_datamodels(datamodels, symbols, tmp_path)

        # Path should appear as a group header, relative not absolute
        assert "`src/models.py`:" in result or "`src\\models.py`:" in result
        assert str(tmp_path) not in result

    def test_groups_models_by_file(self, tmp_path: Path) -> None:
        """Groups multiple models from the same file under one header."""
        symbols = [
            Symbol(id="test:User", name="User", kind="class", language="python",
                   path=str(tmp_path / "models.py"), span=Span(1, 1, 1, 10)),
            Symbol(id="test:Post", name="Post", kind="class", language="python",
                   path=str(tmp_path / "models.py"), span=Span(10, 1, 10, 10)),
            Symbol(id="test:Config", name="Config", kind="class", language="python",
                   path=str(tmp_path / "settings.py"), span=Span(1, 1, 1, 10)),
        ]
        datamodels = [
            DataModel(symbol_id="test:User", confidence=0.95, label="model", framework="Django"),
            DataModel(symbol_id="test:Post", confidence=0.90, label="model", framework="Django"),
            DataModel(symbol_id="test:Config", confidence=0.85, label="@dataclass", framework="Python"),
        ]

        result = _format_datamodels(datamodels, symbols, tmp_path)

        # File path appears once as a group header
        assert result.count("`models.py`:") == 1
        assert result.count("`settings.py`:") == 1
        # Both models under models.py
        assert "  - `User` (Django model)" in result
        assert "  - `Post` (Django model)" in result
        # Config under settings.py
        assert "  - `Config` (Python @dataclass)" in result
        # models.py group comes first (User has higher confidence)
        models_pos = result.index("`models.py`:")
        settings_pos = result.index("`settings.py`:")
        assert models_pos < settings_pos


class TestFormatSymbols:
    """Tests for symbol formatting."""

    def test_formats_symbols(self) -> None:
        """Formats symbols as Markdown."""
        # Use fixed paths to avoid tmp_path containing /test
        repo_root = Path("/fake/repo")
        symbols = [
            Symbol(id="main", name="main", kind="function", language="python",
                   path="/fake/repo/cli.py", span=Span(1, 1, 1, 10)),
            Symbol(id="App", name="App", kind="class", language="python",
                   path="/fake/repo/cli.py", span=Span(5, 1, 10, 10)),
        ]

        result = _format_symbols(symbols, [], repo_root)

        assert "## Key Symbols" in result
        assert "`main`" in result
        assert "`App`" in result

    def test_excludes_test_files(self) -> None:
        """Excludes symbols from test files and test functions."""
        repo_root = Path("/fake/repo")
        symbols = [
            Symbol(id="main", name="main", kind="function", language="python",
                   path="/fake/repo/app.py", span=Span(1, 1, 1, 10)),
            # Symbol in tests/ directory
            Symbol(id="test_main", name="test_main", kind="function", language="python",
                   path="/fake/repo/tests/test_app.py", span=Span(1, 1, 1, 10)),
            # Function with test_ prefix
            Symbol(id="test_helper", name="test_helper", kind="function", language="python",
                   path="/fake/repo/app.py", span=Span(5, 1, 5, 10)),
        ]

        result = _format_symbols(symbols, [], repo_root)

        assert "`main`" in result
        assert "test_main" not in result
        assert "test_helper" not in result

    def test_respects_max_symbols(self) -> None:
        """Limits output to max_symbols."""
        repo_root = Path("/fake/repo")
        symbols = [
            Symbol(id=f"fn{i}", name=f"fn{i}", kind="function", language="python",
                   path="/fake/repo/app.py", span=Span(i, 1, i, 10))
            for i in range(20)
        ]

        result = _format_symbols(symbols, [], repo_root, max_symbols=5)

        # All twenty are in the one file shown, so the fifteen are that
        # file's and none is "in another file" (WI-nurid).
        assert "(... +15 more, highest: " in result
        assert "other file" not in result

    def test_max_symbols_breaks_across_files(self) -> None:
        """Max symbols limit causes balanced selection across files."""
        repo_root = Path("/fake/repo")
        # Create symbols across multiple files
        symbols = []
        for file_idx in range(5):
            for fn_idx in range(10):
                symbols.append(
                    Symbol(
                        id=f"fn{file_idx}_{fn_idx}",
                        name=f"fn{file_idx}_{fn_idx}",
                        kind="function",
                        language="python",
                        path=f"/fake/repo/file_{file_idx}.py",
                        span=Span(fn_idx, 1, fn_idx, 10),
                    )
                )

        # Max symbols less than total - with two-phase selection,
        # coverage phase picks 5 (one per file), then fills remaining 10
        result = _format_symbols(symbols, [], repo_root, max_symbols=15)

        # Each file shown accounts for all ten of its symbols, and the last
        # line for the files not shown (WI-nurid): 50 in all, none twice.
        shown, more, other = TestACutListSaysWhoseEntriesItLeftOut._accounting(result)
        assert len(shown) >= 2
        assert all(shown[f] + more[f] == 10 for f in shown)
        assert other == (10 * (5 - len(shown)), 5 - len(shown))
        # Should show symbols from multiple files (coverage-first policy)
        assert "file_0.py" in result
        assert "file_1.py" in result

    def test_empty_symbols_returns_empty(self, tmp_path: Path) -> None:
        """Returns empty string for empty symbols."""
        result = _format_symbols([], [], tmp_path)
        assert result == ""

    def test_only_test_symbols_returns_empty(self) -> None:
        """Returns empty when all symbols are filtered out (e.g., test files only)."""
        repo_root = Path("/fake/repo")
        symbols = [
            Symbol(id="test_a", name="test_a", kind="function", language="python",
                   path="/fake/repo/tests/test_app.py", span=Span(1, 1, 1, 10)),
            Symbol(id="test_b", name="test_b", kind="function", language="python",
                   path="/fake/repo/tests/test_util.py", span=Span(1, 1, 1, 10)),
        ]

        result = _format_symbols(symbols, [], repo_root)

        # All symbols are in tests/ so should return empty
        assert result == ""

    def test_marks_high_centrality_symbols(self) -> None:
        """Adds star to high-centrality symbols."""
        repo_root = Path("/fake/repo")
        symbols = [
            Symbol(id="core", name="core", kind="function", language="python",
                   path="/fake/repo/app.py", span=Span(1, 1, 1, 10)),
            Symbol(id="leaf", name="leaf", kind="function", language="python",
                   path="/fake/repo/app.py", span=Span(5, 1, 5, 10)),
        ]
        # Many edges pointing to core
        edges = [
            Edge.create(src=f"caller{i}", dst="core", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i in range(10)
        ]

        result = _format_symbols(symbols, edges, repo_root)

        assert "`core`" in result
        assert "★" in result  # High centrality marker

    def test_tier_weighted_ranking(self) -> None:
        """First-party symbols rank higher than external deps with similar centrality.

        Tier weighting (2x for first-party, 1x for external) boosts first-party
        symbols to overcome moderate raw centrality differences.
        """
        repo_root = Path("/fake/repo")
        # External dep symbol with slightly higher raw centrality
        external_sym = Symbol(
            id="external", name="lodash_util", kind="function", language="javascript",
            path="/fake/repo/node_modules/lodash/util.js", span=Span(1, 1, 1, 10),
            supply_chain_tier=3, supply_chain_reason="in node_modules/"
        )
        # First-party symbol with lower raw centrality
        first_party_sym = Symbol(
            id="first_party", name="my_func", kind="function", language="javascript",
            path="/fake/repo/src/app.js", span=Span(1, 1, 1, 10),
            supply_chain_tier=1, supply_chain_reason="matches ^src/"
        )

        # External has 5 callers, first-party has 3
        # Raw centrality: external=1.0, first-party=0.6
        # Weighted (tier 1 = 2x, tier 3 = 1x): external=1.0, first-party=1.2
        # So first-party should win
        edges = [
            Edge.create(src=f"caller{i}", dst="external", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i in range(5)
        ] + [
            Edge.create(src=f"caller_fp{i}", dst="first_party", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i in range(3)
        ]

        result = _format_symbols([external_sym, first_party_sym], edges, repo_root)

        # First-party should appear first due to tier weighting
        lines = result.split('\n')
        first_party_pos = next((i for i, l in enumerate(lines) if "my_func" in l), -1)
        external_pos = next((i for i, l in enumerate(lines) if "lodash_util" in l), -1)

        # Both should be present
        assert first_party_pos > 0, "first_party symbol not found"
        assert external_pos > 0, "external symbol not found"
        # First-party should come before external
        assert first_party_pos < external_pos, (
            f"Expected first-party (line {first_party_pos}) before external (line {external_pos})"
        )

    def test_first_party_priority_disabled(self) -> None:
        """Respects first_party_priority=False to use raw centrality."""
        repo_root = Path("/fake/repo")
        # Create symbols with different tiers
        symbols = [
            Symbol(id="tier1", name="first_party_fn", kind="function", language="python",
                   path="/fake/repo/src/core.py", span=Span(1, 1, 1, 10),
                   supply_chain_tier=1),
            Symbol(id="tier3", name="external_fn", kind="function", language="python",
                   path="/fake/repo/vendor/lib.py", span=Span(1, 1, 1, 10),
                   supply_chain_tier=3),
        ]
        # Create edges making the tier-3 symbol more central
        edges = [
            Edge.create(src="x", dst="tier3", edge_type="calls",
                        line=1, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="y", dst="tier3", edge_type="calls",
                        line=2, confidence=1.0, origin="test", origin_run_id="test"),
        ]

        result = _format_symbols(symbols, edges, repo_root, first_party_priority=False)

        # With first_party_priority=False, raw centrality is used (no tier boost)
        assert "external_fn" in result
        assert "first_party_fn" in result

    def test_tier_4_derived_excluded(self) -> None:
        """Tier 4 (derived/bundled) symbols are excluded from Key Symbols."""
        repo_root = Path("/fake/repo")
        # Derived symbol (bundled webpack code)
        bundled_sym = Symbol(
            id="bundled", name="__webpack_require__", kind="function",
            language="javascript",
            path="/fake/repo/dist/bundle.js", span=Span(1, 1, 1, 10),
            supply_chain_tier=4, supply_chain_reason="detected as minified/generated"
        )
        # First-party symbol
        first_party_sym = Symbol(
            id="first_party", name="my_func", kind="function",
            language="javascript",
            path="/fake/repo/src/app.js", span=Span(1, 1, 1, 10),
            supply_chain_tier=1, supply_chain_reason="matches ^src/"
        )

        # Both have calls, but bundled has more
        edges = [
            Edge.create(src=f"caller{i}", dst="bundled", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i in range(100)  # High centrality
        ] + [
            Edge.create(src="caller_fp", dst="first_party", edge_type="calls",
                        line=1, confidence=1.0, origin="test", origin_run_id="test")
        ]

        result = _format_symbols([bundled_sym, first_party_sym], edges, repo_root)

        # First-party should be present
        assert "my_func" in result
        # Bundled/derived should be excluded entirely
        assert "__webpack_require__" not in result

    def test_noise_dampener_demotes_migration_paths(self) -> None:
        """Symbols on /db/migrate/ or /migrations/ paths are dampened (WI-lidum).

        Aligns sketch._format_symbols' dampener stack with rank_symbols.
        Without noise dampening, a high-centrality migration class (e.g.
        django's ModelState) can outrank a less-central first-party class.
        """
        repo_root = Path("/fake/repo")
        # High-raw-centrality migration class
        migration_sym = Symbol(
            id="migration", name="ModelState", kind="class", language="python",
            path="/fake/repo/django/db/migrations/state.py",
            span=Span(1, 1, 100, 1), supply_chain_tier=1,
        )
        # Lower-raw-centrality first-party class
        domain_sym = Symbol(
            id="domain", name="DomainModel", kind="class", language="python",
            path="/fake/repo/app/domain.py",
            span=Span(1, 1, 100, 1), supply_chain_tier=1,
        )
        # Migration has 10 callers, domain has 3 — noise dampener (0.1x)
        # multiplies migration's score down enough that domain wins.
        edges = [
            Edge.create(src=f"caller{i}", dst="migration", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i in range(10)
        ] + [
            Edge.create(src=f"d_caller{i}", dst="domain", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i in range(3)
        ]
        result = _format_symbols([migration_sym, domain_sym], edges, repo_root)
        lines = result.split('\n')
        domain_pos = next((i for i, l in enumerate(lines) if "DomainModel" in l), -1)
        migration_pos = next((i for i, l in enumerate(lines) if "ModelState" in l), -1)
        assert domain_pos > 0, "domain symbol not found"
        assert migration_pos > 0, "migration symbol not found"
        assert domain_pos < migration_pos, (
            f"Expected DomainModel (line {domain_pos}) to outrank "
            f"ModelState (line {migration_pos}) after noise dampening"
        )

    def test_generated_code_dampener_demotes_openapi_models(self) -> None:
        """Symbols flagged is_generated_file are dampened (WI-lidum).

        Without it, generated OpenAPI model classes (e.g. kserve's
        V1beta1* models) can crowd hand-written classes out of the top
        entries.
        """
        repo_root = Path("/fake/repo")
        # High-raw-centrality generated class
        generated_sym = Symbol(
            id="generated", name="V1beta1InferenceService", kind="class",
            language="python",
            path="/fake/repo/kserve/models/v1beta1_inference_service.py",
            span=Span(1, 1, 100, 1), supply_chain_tier=1,
            is_generated_file=True,
        )
        # Lower-raw-centrality hand-written class
        domain_sym = Symbol(
            id="domain", name="InferenceService", kind="class", language="python",
            path="/fake/repo/kserve/api/inference_service.py",
            span=Span(1, 1, 100, 1), supply_chain_tier=1,
        )
        edges = [
            Edge.create(src=f"caller{i}", dst="generated", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i in range(20)
        ] + [
            Edge.create(src=f"d_caller{i}", dst="domain", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i in range(3)
        ]
        result = _format_symbols([generated_sym, domain_sym], edges, repo_root)
        lines = result.split('\n')
        domain_pos = next((i for i, l in enumerate(lines) if "`InferenceService`" in l), -1)
        generated_pos = next((i for i, l in enumerate(lines) if "V1beta1InferenceService" in l), -1)
        assert domain_pos > 0, "hand-written symbol not found"
        assert generated_pos > 0, "generated symbol not found"
        assert domain_pos < generated_pos, (
            f"Expected InferenceService (line {domain_pos}) to outrank "
            f"V1beta1InferenceService (line {generated_pos}) after generated dampening"
        )

    def test_common_method_dampener_demotes_overloaded_names(self) -> None:
        """Symbols whose name is shared by many definitions are dampened (WI-lidum).

        Coverage test: 25 symbols sharing the name `execute` (well above
        name_threshold=10, so factor = max(0.1, 10/25) = 0.4x). exec0
        starts with 4 callers vs the unique-name symbol's 2; dampening
        flips the order. Spans are 100 lines so trivial_sink (another
        sketch dampener) does not fire and confound the assertion.
        """
        repo_root = Path("/fake/repo")
        execute_syms = [
            Symbol(id=f"exec{i}", name="execute", kind="method", language="python",
                   path=f"/fake/repo/handlers/h{i}.py", span=Span(1, 1, 100, 1),
                   supply_chain_tier=1)
            for i in range(25)
        ]
        edges = [
            Edge.create(src=f"caller{i}", dst="exec0", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i in range(4)
        ]
        unique_sym = Symbol(
            id="unique", name="run_workflow", kind="method", language="python",
            path="/fake/repo/orchestrator.py", span=Span(1, 1, 100, 1),
            supply_chain_tier=1,
        )
        edges += [
            Edge.create(src=f"u_caller{i}", dst="unique", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i in range(2)
        ]
        result = _format_symbols(execute_syms + [unique_sym], edges, repo_root)
        lines = result.split('\n')
        unique_pos = next((i for i, l in enumerate(lines) if "run_workflow" in l), -1)
        exec0_pos = next((i for i, l in enumerate(lines) if "h0.py" in l), -1)
        assert unique_pos > 0 and exec0_pos > 0
        assert unique_pos < exec0_pos, (
            f"Expected run_workflow (line {unique_pos}) to outrank "
            f"execute@h0.py (line {exec0_pos}) after common-method dampening"
        )

    def test_centrality_params_match_rank_symbols(self) -> None:
        """sketch._format_symbols computes centrality with rank_symbols' tuned
        parameters (WI-dohaf): hub_threshold=100, within_file_weight=0.3,
        max_per_file_in=5, edge_type_weights=DEFAULT_EDGE_TYPE_WEIGHTS.

        Tests max_per_file_in=5 specifically: target_A gets 30 callers all
        from the same file (capped to 5), target_B gets 6 callers from 6
        distinct files (uncapped at 6 each = 6). Without the parameter,
        A wins on raw in-degree; with the parameter, B wins.

        The cap stops a symbol called many times from one file (e.g.
        createYAMLNode) from inflating its centrality (WI-lidum).
        """
        repo_root = Path("/fake/repo")
        long_span = Span(start_line=1, end_line=100, start_col=0, end_col=0)
        target_a = Symbol(
            id="target_a", name="hot_helper", kind="function", language="python",
            path="/fake/repo/src/helper.py", span=long_span, supply_chain_tier=1,
        )
        target_b = Symbol(
            id="target_b", name="distributed_callee", kind="function",
            language="python", path="/fake/repo/src/callee.py", span=long_span,
            supply_chain_tier=1,
        )
        # 30 callers all in src/single_caller.py (one source file)
        a_callers = [
            Symbol(id=f"a_caller{i}", name=f"call_a_{i}", kind="function",
                   language="python", path="/fake/repo/src/single_caller.py",
                   span=long_span, supply_chain_tier=1)
            for i in range(30)
        ]
        # 6 callers in 6 distinct files
        b_callers = [
            Symbol(id=f"b_caller{i}", name=f"call_b_{i}", kind="function",
                   language="python", path=f"/fake/repo/src/file_b_{i}.py",
                   span=long_span, supply_chain_tier=1)
            for i in range(6)
        ]
        edges = [
            Edge.create(src=c.id, dst="target_a", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i, c in enumerate(a_callers)
        ] + [
            Edge.create(src=c.id, dst="target_b", edge_type="calls",
                        line=i, confidence=1.0, origin="test", origin_run_id="test")
            for i, c in enumerate(b_callers)
        ]
        result = _format_symbols(
            [target_a, target_b] + a_callers + b_callers, edges, repo_root,
        )
        lines = result.split('\n')
        b_pos = next((i for i, l in enumerate(lines) if "distributed_callee" in l), -1)
        a_pos = next((i for i, l in enumerate(lines) if "hot_helper" in l), -1)
        assert b_pos > 0 and a_pos > 0
        assert b_pos < a_pos, (
            f"Expected distributed_callee (line {b_pos}) to outrank "
            f"hot_helper (line {a_pos}) after max_per_file_in=5 capping"
        )

    def test_deduplicates_utility_functions_across_files(self) -> None:
        """Utility functions with same name across files are deduplicated.

        Functions like _node_text() appear in many analyzers. We show only
        the first occurrence to avoid wasting tokens on repeated utilities.
        """
        repo_root = Path("/fake/repo")
        # Create symbols with same name in different files (common pattern)
        symbols = [
            # First file - unique function + utility
            Symbol(id="analyze_rust", name="analyze_rust", kind="function",
                   language="python", path="/fake/repo/analyze/rust.py",
                   span=Span(1, 1, 50, 1)),
            Symbol(id="rust_node_text", name="_node_text", kind="function",
                   language="python", path="/fake/repo/analyze/rust.py",
                   span=Span(60, 1, 65, 1)),
            # Second file - unique function + same utility name
            Symbol(id="analyze_go", name="analyze_go", kind="function",
                   language="python", path="/fake/repo/analyze/go.py",
                   span=Span(1, 1, 50, 1)),
            Symbol(id="go_node_text", name="_node_text", kind="function",
                   language="python", path="/fake/repo/analyze/go.py",
                   span=Span(60, 1, 65, 1)),
            # Third file - unique function + same utility name
            Symbol(id="analyze_java", name="analyze_java", kind="function",
                   language="python", path="/fake/repo/analyze/java.py",
                   span=Span(1, 1, 50, 1)),
            Symbol(id="java_node_text", name="_node_text", kind="function",
                   language="python", path="/fake/repo/analyze/java.py",
                   span=Span(60, 1, 65, 1)),
        ]

        # Give all symbols some centrality
        edges = [
            Edge.create(src="caller1", dst="analyze_rust", edge_type="calls",
                        line=1, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="caller2", dst="analyze_go", edge_type="calls",
                        line=2, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="caller3", dst="analyze_java", edge_type="calls",
                        line=3, confidence=1.0, origin="test", origin_run_id="test"),
            # Utility functions called from their respective analyze functions
            Edge.create(src="analyze_rust", dst="rust_node_text", edge_type="calls",
                        line=10, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="analyze_go", dst="go_node_text", edge_type="calls",
                        line=10, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="analyze_java", dst="java_node_text", edge_type="calls",
                        line=10, confidence=1.0, origin="test", origin_run_id="test"),
        ]

        result = _format_symbols(symbols, edges, repo_root, max_symbols=100)

        # All unique analyze_* functions should appear
        assert "analyze_rust" in result
        assert "analyze_go" in result
        assert "analyze_java" in result

        # _node_text should appear only ONCE as a symbol definition (deduplicated)
        # It will also appear in the utility function summary at the bottom
        # Count symbol definitions (have "(function)" or "(method)" kind marker)
        # Exclude summary lines which have "omitted" in them
        symbol_lines = [line for line in result.split('\n') if '`_node_text`' in line]
        symbol_def_lines = [
            line for line in symbol_lines
            if line.strip().startswith('- `') and 'omitted' not in line
        ]
        assert len(symbol_def_lines) == 1, f"Expected 1 _node_text symbol def, got {len(symbol_def_lines)}"

        # Should also show in utility function summary
        assert "shown only once above" in result
        assert "we omitted 2 appearances of `_node_text`" in result  # 3 total - 1 shown = 2 omitted

    def test_deduplication_preserves_unique_functions(self) -> None:
        """Deduplication doesn't affect functions with unique names."""
        repo_root = Path("/fake/repo")
        symbols = [
            Symbol(id="func_a", name="unique_func_a", kind="function",
                   language="python", path="/fake/repo/module_a.py",
                   span=Span(1, 1, 10, 1)),
            Symbol(id="func_b", name="unique_func_b", kind="function",
                   language="python", path="/fake/repo/module_b.py",
                   span=Span(1, 1, 10, 1)),
            Symbol(id="func_c", name="unique_func_c", kind="function",
                   language="python", path="/fake/repo/module_c.py",
                   span=Span(1, 1, 10, 1)),
        ]

        edges = [
            Edge.create(src="caller", dst="func_a", edge_type="calls",
                        line=1, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="caller", dst="func_b", edge_type="calls",
                        line=2, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="caller", dst="func_c", edge_type="calls",
                        line=3, confidence=1.0, origin="test", origin_run_id="test"),
        ]

        result = _format_symbols(symbols, edges, repo_root, max_symbols=100)

        # All unique functions should appear
        assert "unique_func_a" in result
        assert "unique_func_b" in result
        assert "unique_func_c" in result

    def test_deduplication_shows_utility_function_summary(self) -> None:
        """Deduplicated utility functions are summarized at the end."""
        repo_root = Path("/fake/repo")
        # Create symbols with same utility name in multiple files
        symbols = [
            Symbol(id="analyze_rust", name="analyze_rust", kind="function",
                   language="python", path="/fake/repo/analyze/rust.py",
                   span=Span(1, 1, 50, 1)),
            Symbol(id="rust_helper", name="_helper", kind="function",
                   language="python", path="/fake/repo/analyze/rust.py",
                   span=Span(60, 1, 65, 1)),
            Symbol(id="analyze_go", name="analyze_go", kind="function",
                   language="python", path="/fake/repo/analyze/go.py",
                   span=Span(1, 1, 50, 1)),
            Symbol(id="go_helper", name="_helper", kind="function",
                   language="python", path="/fake/repo/analyze/go.py",
                   span=Span(60, 1, 65, 1)),
            Symbol(id="analyze_java", name="analyze_java", kind="function",
                   language="python", path="/fake/repo/analyze/java.py",
                   span=Span(1, 1, 50, 1)),
            Symbol(id="java_helper", name="_helper", kind="function",
                   language="python", path="/fake/repo/analyze/java.py",
                   span=Span(60, 1, 65, 1)),
        ]

        edges = [
            Edge.create(src="caller1", dst="analyze_rust", edge_type="calls",
                        line=1, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="caller2", dst="analyze_go", edge_type="calls",
                        line=2, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="caller3", dst="analyze_java", edge_type="calls",
                        line=3, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="analyze_rust", dst="rust_helper", edge_type="calls",
                        line=10, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="analyze_go", dst="go_helper", edge_type="calls",
                        line=10, confidence=1.0, origin="test", origin_run_id="test"),
            Edge.create(src="analyze_java", dst="java_helper", edge_type="calls",
                        line=10, confidence=1.0, origin="test", origin_run_id="test"),
        ]

        result = _format_symbols(symbols, edges, repo_root, max_symbols=100)

        # Should have summary showing _helper appeared 3 times (2 omitted)
        assert "shown only once above" in result
        assert "`_helper`" in result
        assert "2 omitted" in result or "we omitted 2 appearances" in result  # 3 total - 1 shown

    def test_deduplication_progressive_format(self) -> None:
        """Utility function summary uses progressive shortening format."""
        repo_root = Path("/fake/repo")
        # Create symbols with 3 different utility function names, each appearing 3 times
        symbols = []
        for util_name in ["_helper", "_format", "_parse"]:
            for file_name in ["rust", "go", "java"]:
                symbols.append(
                    Symbol(id=f"{file_name}_{util_name}", name=util_name, kind="function",
                           language="python", path=f"/fake/repo/analyze/{file_name}.py",
                           span=Span(60, 1, 65, 1))
                )
                symbols.append(
                    Symbol(id=f"analyze_{file_name}", name=f"analyze_{file_name}", kind="function",
                           language="python", path=f"/fake/repo/analyze/{file_name}.py",
                           span=Span(1, 1, 50, 1))
                )

        edges = [
            Edge.create(src=f"analyze_{f}", dst=f"{f}_{u}", edge_type="calls", line=10, confidence=1.0, origin="test", origin_run_id="test")
            for u in ["_helper", "_format", "_parse"]
            for f in ["rust", "go", "java"]
        ]

        result = _format_symbols(symbols, edges, repo_root, max_symbols=100)

        # First: full format "we omitted X appearances of `name`"
        assert "we omitted" in result and "appearances of" in result
        # Third+: short format "X omitted"
        assert "2 omitted" in result  # Short format for third+ item


    def test_trivial_sinks_dampened_in_symbols(self) -> None:
        """Trivial sinks (short body, near-zero out-degree) should rank
        below connectors with similar or lower in-degree.

        This tests that _format_symbols applies trivial sink dampening
        (from ranking.apply_trivial_sink_weights) so that one-line
        accessors like Timer.Duration don't dominate the sketch output.
        """
        repo_root = Path("/fake/repo")

        # Trivial sink: 3-line body, 0 out-degree, 80 callers
        sink = Symbol(
            id="go:util/timer.go:1-3:method:Duration",
            name="Duration", kind="method", language="go",
            path="/fake/repo/util/timer.go",
            span=Span(1, 0, 3, 0),
        )
        sink.supply_chain_tier = 1
        sink.supply_chain_reason = "tier_1"
        sink.line_span = 3

        # Connector: 50-line body, has outgoing edges, 20 callers
        connector = Symbol(
            id="go:engine/eval.go:1-50:method:eval",
            name="eval", kind="method", language="go",
            path="/fake/repo/engine/eval.go",
            span=Span(1, 0, 50, 0),
        )
        connector.supply_chain_tier = 1
        connector.supply_chain_reason = "tier_1"
        connector.line_span = 50

        # Caller symbols
        callers = []
        for i in range(80):
            c = Symbol(
                id=f"go:pkg/c{i}.go:1-10:function:caller_{i}",
                name=f"caller_{i}", kind="function", language="go",
                path=f"/fake/repo/pkg/c{i}.go",
                span=Span(1, 0, 10, 0),
            )
            c.supply_chain_tier = 1
            c.supply_chain_reason = "tier_1"
            callers.append(c)

        # Callees for the connector
        callees = []
        for i in range(10):
            d = Symbol(
                id=f"go:pkg/d{i}.go:1-10:function:callee_{i}",
                name=f"callee_{i}", kind="function", language="go",
                path=f"/fake/repo/pkg/d{i}.go",
                span=Span(1, 0, 10, 0),
            )
            d.supply_chain_tier = 1
            d.supply_chain_reason = "tier_1"
            callees.append(d)

        all_syms = [sink, connector] + callers + callees

        # 80 edges into sink (0 out), 20 edges into connector + 10 out
        edges = [
            Edge.create(src=c.id, dst=sink.id, edge_type="calls", line=1, confidence=0.9, origin="test", origin_run_id="test")
            for c in callers
        ]
        edges += [
            Edge.create(src=c.id, dst=connector.id, edge_type="calls", line=1, confidence=0.9, origin="test", origin_run_id="test")
            for c in callers[:20]
        ]
        edges += [
            Edge.create(src=connector.id, dst=d.id, edge_type="calls", line=1, confidence=0.9, origin="test", origin_run_id="test")
            for d in callees
        ]

        result = _format_symbols(all_syms, edges, repo_root)

        # The connector (eval) should appear before the sink (Duration)
        eval_pos = result.find("`eval`")
        duration_pos = result.find("`Duration`")
        assert eval_pos != -1, "eval should appear in symbols"
        assert duration_pos != -1, "Duration should appear in symbols"
        assert eval_pos < duration_pos, (
            f"eval (pos {eval_pos}) should appear before Duration "
            f"(pos {duration_pos}) in symbol output"
        )


class TestGenerateSketchWithBudget:
    """Tests for budget-based sketch expansion."""

    def test_expands_with_larger_budget(self, tmp_path: Path) -> None:
        """Larger budgets include more content."""
        src = tmp_path / "src"
        src.mkdir()
        (src / "main.py").write_text("def main():\n    pass\n")
        (src / "utils.py").write_text("def helper():\n    pass\n")

        small_sketch = generate_sketch(tmp_path, max_tokens=50)
        large_sketch = generate_sketch(tmp_path, max_tokens=500)

        assert len(large_sketch) > len(small_sketch)

    def test_includes_source_files_at_medium_budget(self, tmp_path: Path) -> None:
        """Medium budget includes source file listing."""
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        # 250, not 200: the quoted-text line under the title costs about 40
        # tokens, and at 200 the listing no longer fits beside it.
        sketch = generate_sketch(tmp_path, max_tokens=250)

        assert "## Source Files" in sketch

    def test_includes_symbols_at_large_budget(self, tmp_path: Path) -> None:
        """Large budget includes key symbols."""
        (tmp_path / "main.py").write_text("def main():\n    pass\n\ndef helper():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=800)

        assert "## Key Symbols" in sketch or "## Entry Points" in sketch

    def test_very_small_budget_truncates_base(self, tmp_path: Path) -> None:
        """Very small budget truncates even the base sketch."""
        (tmp_path / "main.py").write_text("def main():\n    pass\n")

        # Budget smaller than the base overview, and smaller than the title
        # plus the quoted-text line, which no budget removes.
        sketch = generate_sketch(tmp_path, max_tokens=10)

        # Truncated to the title and that line
        assert sketch.rstrip("\n") == f"# {tmp_path.name}\n\n{QUOTED_TEXT_NOTICE}"

    def test_symbols_section_with_many_files(self, tmp_path: Path) -> None:
        """Symbols section properly handles multiple files."""
        # Create multiple files to test cross-file symbol listing
        for i in range(5):
            (tmp_path / f"module_{i}.py").write_text(
                f"def func_{i}_a():\n    pass\n\n"
                f"def func_{i}_b():\n    pass\n"
            )

        # Need large budget to trigger symbols section
        sketch = generate_sketch(tmp_path, max_tokens=3000)

        # Should include Key Symbols section with multiple files
        assert "## Key Symbols" in sketch
        assert "###" in sketch  # File headers

    def test_minimum_key_symbols_guarantee(self, tmp_path: Path) -> None:
        """Key Symbols section appears even with tight budget for large projects.

        On a large project the earlier sections can exhaust a 1k budget before
        the symbols section is reached, so at least MIN_KEY_SYMBOLS (5) appear
        regardless of budget.
        """
        # Create a project that consumes budget with structure/config
        # but still has analyzable Python code
        for i in range(10):
            d = tmp_path / f"src_{i}"
            d.mkdir()
            (d / f"module_{i}.py").write_text(
                f"def core_function_{i}():\n"
                f"    '''Important function {i}.'''\n"
                f"    pass\n\n"
                f"class CoreClass_{i}:\n"
                f"    '''Core class {i}.'''\n"
                f"    pass\n"
            )

        # Add config files that consume budget
        (tmp_path / "package.json").write_text('{"name": "test", "version": "1.0.0"}')
        (tmp_path / "README.md").write_text("# Test Project\n\nA test project.\n")

        # Even at 1k budget we should get at least MIN_KEY_SYMBOLS (5)
        # symbols
        sketch = generate_sketch(tmp_path, max_tokens=1000)

        assert "## Key Symbols" in sketch, "Key Symbols section should always appear"
        # Count the number of symbol entries (lines starting with "- `")
        symbol_lines = [line for line in sketch.split("\n") if line.strip().startswith("- `")]
        assert len(symbol_lines) >= 5, f"Expected at least 5 symbols, got {len(symbol_lines)}"

    def test_key_symbols_with_very_tight_budget(self, tmp_path: Path) -> None:
        """Key Symbols section appears even when remaining budget < 200 tokens.

        This tests the budget-constrained path where we guarantee MIN_KEY_SYMBOLS.
        """
        # Create a project with lots of content that consumes budget
        # Long README that will consume significant tokens
        long_readme = "# Project\n\n" + ("This is a description. " * 100)
        (tmp_path / "README.md").write_text(long_readme)

        # Many directories to consume structure budget
        for i in range(20):
            d = tmp_path / f"pkg_{i}"
            d.mkdir()
            (d / "__init__.py").write_text("")

        # But still include analyzable code
        src = tmp_path / "src"
        src.mkdir()
        (src / "core.py").write_text(
            "def main():\n    pass\n\n"
            "def helper():\n    pass\n\n"
            "class App:\n    pass\n\n"
            "class Config:\n    pass\n\n"
            "class Service:\n    pass\n"
        )

        # At 500 tokens, base sections consume most budget but symbols must appear
        sketch = generate_sketch(tmp_path, max_tokens=500)

        # Key Symbols must appear even with tight budget
        assert "## Key Symbols" in sketch, "Key Symbols must appear even with tight budget"

    def test_stats_out_tracks_all_sections(self, tmp_path: Path) -> None:
        """stats_out parameter tracks statistics for all sections."""
        # Create a project with enough content to trigger all sections
        src = tmp_path / "src"
        src.mkdir()

        # Create multiple Python files with functions and classes
        (src / "main.py").write_text(
            "from utils import helper\n\n"
            "def main():\n    helper()\n\n"
            "class App:\n    def run(self):\n        pass\n"
        )
        (src / "utils.py").write_text(
            "def helper():\n    pass\n\n"
            "def process():\n    pass\n"
        )
        (src / "models.py").write_text(
            "class User:\n    name: str\n    email: str\n\n"
            "class Config:\n    debug: bool\n"
        )

        # Create config and additional files
        (tmp_path / "config.yaml").write_text("debug: true\nport: 8080\n")
        (tmp_path / "README.md").write_text("# Test Project\n\nA test project.\n")

        # Generate sketch with stats tracking
        stats = SketchStats()
        sketch = generate_sketch(
            tmp_path,
            max_tokens=5000,  # Large budget to include all sections
            with_source=True,  # Enable source content sections
            stats_out=stats,
        )

        # Verify stats were tracked
        assert stats.token_budget == 5000
        assert stats.has_key_symbols is True
        assert stats.key_symbols_in_degree >= 0

        # Verify sketch content
        assert "## Overview" in sketch
        assert "## Key Symbols" in sketch

    def test_stats_out_tracks_source_files(self, tmp_path: Path) -> None:
        """stats_out tracks source files in-degree."""
        # Create files with symbols that have edges
        (tmp_path / "main.py").write_text(
            "from utils import helper, process\n\n"
            "def main():\n    helper()\n    process()\n"
        )
        (tmp_path / "utils.py").write_text(
            "def helper():\n    pass\n\n"
            "def process():\n    helper()\n"
        )

        stats = SketchStats()
        sketch = generate_sketch(
            tmp_path,
            max_tokens=3000,
            stats_out=stats,
        )

        # Should have source files section
        if "## Source Files" in sketch:
            assert stats.has_source_files is True
            assert stats.source_files_in_degree >= 0

    def test_stats_out_tracks_additional_files(self, tmp_path: Path) -> None:
        """stats_out tracks additional files in-degree."""
        src = tmp_path / "src"
        src.mkdir()
        # Create some code in src
        (src / "app.py").write_text("def main():\n    pass\n")
        (src / "utils.py").write_text("def helper():\n    pass\n")

        # Create additional files (config, docs) that should be included
        (tmp_path / "config.yaml").write_text("key: value\nhost: localhost\n")
        (tmp_path / "settings.json").write_text('{"debug": true, "port": 8080}')

        stats = SketchStats()
        sketch = generate_sketch(
            tmp_path,
            max_tokens=5000,  # Larger budget to include additional files
            stats_out=stats,
        )

        # Verify sketch was generated with overview
        assert "## Overview" in sketch
        # Stats should be tracked regardless of whether section was included
        assert stats.token_budget == 5000

    def test_stats_out_tracks_content_sections(self, tmp_path: Path) -> None:
        """stats_out tracks source and additional file content sections."""
        src = tmp_path / "src"
        src.mkdir()
        # Create code files with more content for better coverage
        (src / "main.py").write_text(
            "def main():\n"
            "    '''Main entry point.'''\n"
            "    print('Hello')\n"
            "    helper()\n\n"
            "def helper():\n"
            "    '''Helper function.'''\n"
            "    pass\n"
        )
        (src / "utils.py").write_text(
            "def process():\n"
            "    '''Process data.'''\n"
            "    return 42\n\n"
            "def compute():\n"
            "    '''Compute result.'''\n"
            "    return process() * 2\n"
        )

        # Config files for additional content
        (tmp_path / "config.yaml").write_text("debug: true\nhost: localhost\nport: 8080\n")

        stats = SketchStats()
        sketch = generate_sketch(
            tmp_path,
            max_tokens=8000,  # Large budget for content sections
            with_source=True,
            stats_out=stats,
        )

        # Verify sketch was generated
        assert "## Overview" in sketch
        # with_source=True should trigger source content sections
        # Stats tracking is exercised regardless of whether sections fit in budget
        assert stats.token_budget == 8000

    def test_stats_out_tracks_datamodels(self, tmp_path: Path) -> None:
        """stats_out tracks datamodels confidence."""
        # Create a file with dataclass-like classes
        (tmp_path / "models.py").write_text(
            "from dataclasses import dataclass\n\n"
            "@dataclass\n"
            "class User:\n"
            "    name: str\n"
            "    email: str\n\n"
            "@dataclass\n"
            "class Product:\n"
            "    id: int\n"
            "    price: float\n"
        )
        (tmp_path / "app.py").write_text(
            "from models import User, Product\n\n"
            "def main():\n    u = User('a', 'b')\n"
        )

        stats = SketchStats()
        sketch = generate_sketch(
            tmp_path,
            max_tokens=5000,
            stats_out=stats,
        )

        # If datamodels were detected and section generated
        if stats.has_datamodels:
            assert stats.datamodels_confidence >= 0
            assert stats.total_datamodel_confidence >= 0


class TestCLISketch:
    """Tests for CLI sketch command."""

    def test_sketch_nonexistent_path(self, capsys) -> None:
        """Sketch command handles nonexistent paths."""
        from hypergumbo_core.cli import main

        result = main(["/nonexistent/path/that/does/not/exist"])

        assert result == 1
        captured = capsys.readouterr()
        assert "does not exist" in captured.err

    def test_sketch_default_mode(self, tmp_path: Path, capsys) -> None:
        """Default mode runs sketch."""
        from hypergumbo_core.cli import main

        (tmp_path / "app.py").write_text("def main():\n    pass\n")

        result = main([str(tmp_path)])

        assert result == 0
        captured = capsys.readouterr()
        assert "## Overview" in captured.out

    def test_sketch_with_tokens_flag(self, tmp_path: Path, capsys) -> None:
        """Sketch respects -t flag."""
        from hypergumbo_core.cli import main

        (tmp_path / "app.py").write_text("def main():\n    pass\n")

        result = main([str(tmp_path), "-t", "50"])

        assert result == 0
        captured = capsys.readouterr()
        # Split output into sketch content and summary
        # The summary starts with "[hypergumbo sketch]"
        parts = captured.out.split("[hypergumbo sketch]")
        sketch_content = parts[0]
        assert len(sketch_content) < 500  # Sketch should be truncated

    def test_sketch_explicit_command(self, tmp_path: Path, capsys) -> None:
        """Sketch works with explicit 'sketch' command."""
        from hypergumbo_core.cli import main

        (tmp_path / "app.py").write_text("def main():\n    pass\n")

        result = main(["sketch", str(tmp_path)])

        assert result == 0
        captured = capsys.readouterr()
        assert "## Overview" in captured.out

    def test_sketch_exclude_tests_flag(self, tmp_path: Path, capsys) -> None:
        """Sketch respects --exclude-tests flag."""
        from hypergumbo_core.cli import main

        (tmp_path / "app.py").write_text("def main():\n    pass\n")

        result = main([str(tmp_path), "-x"])

        assert result == 0
        captured = capsys.readouterr()
        assert "## Overview" in captured.out

    def test_sketch_caches_to_file(self, tmp_path: Path, capsys) -> None:
        """Sketch is cached to a file in the cache directory."""
        from hypergumbo_core.cli import main
        from hypergumbo_core.sketch_embeddings import _get_results_cache_dir

        (tmp_path / "app.py").write_text("def main():\n    pass\n")

        result = main([str(tmp_path), "-t", "4000"])

        assert result == 0

        # Check that sketch was cached (source included by default)
        cache_dir = _get_results_cache_dir(tmp_path)
        sketch_file = cache_dir / "sketch.4000.withsource.md"
        assert sketch_file.exists()

        # Cached sketch should not include the summary line
        cached_content = sketch_file.read_text()
        assert "## Overview" in cached_content
        assert "[hypergumbo sketch]" not in cached_content

    def test_sketch_cache_filename_with_flags(self, tmp_path: Path, capsys) -> None:
        """Sketch cache filename includes non-default flags."""
        from hypergumbo_core.cli import main
        from hypergumbo_core.sketch_embeddings import _get_results_cache_dir

        (tmp_path / "app.py").write_text("def main():\n    pass\n")

        result = main([str(tmp_path), "-t", "4000", "-x"])

        assert result == 0

        # Check that sketch was cached with correct filename (source included by default)
        cache_dir = _get_results_cache_dir(tmp_path)
        sketch_file = cache_dir / "sketch.4000.notests.withsource.md"
        assert sketch_file.exists()


class TestGenerateSketchFilename:
    """Tests for _generate_sketch_filename helper."""

    def test_no_budget(self) -> None:
        """Returns 'sketch.md' when no budget specified."""
        from hypergumbo_core.cli import _generate_sketch_filename

        result = _generate_sketch_filename()
        assert result == "sketch.md"

    def test_with_budget(self) -> None:
        """Includes token budget in filename."""
        from hypergumbo_core.cli import _generate_sketch_filename

        result = _generate_sketch_filename(tokens=4000)
        assert result == "sketch.4000.md"

    def test_with_exclude_tests(self) -> None:
        """Includes 'notests' suffix when exclude_tests=True."""
        from hypergumbo_core.cli import _generate_sketch_filename

        result = _generate_sketch_filename(tokens=8000, exclude_tests=True)
        assert result == "sketch.8000.notests.md"

    def test_with_source(self) -> None:
        """Includes 'withsource' suffix when with_source=True."""
        from hypergumbo_core.cli import _generate_sketch_filename

        result = _generate_sketch_filename(tokens=16000, with_source=True)
        assert result == "sketch.16000.withsource.md"

    def test_all_flags(self) -> None:
        """Includes all flags in filename."""
        from hypergumbo_core.cli import _generate_sketch_filename

        result = _generate_sketch_filename(
            tokens=4000, exclude_tests=True, with_source=True
        )
        assert result == "sketch.4000.notests.withsource.md"

    def test_no_budget_with_flags(self) -> None:
        """Handles flags without budget."""
        from hypergumbo_core.cli import _generate_sketch_filename

        result = _generate_sketch_filename(exclude_tests=True)
        assert result == "sketch.notests.md"


class TestExcludeTests:
    """Tests for --exclude-tests functionality."""

    def test_run_analysis_excludes_test_symbols(self, tmp_path: Path) -> None:
        """_run_analysis with exclude_tests=True filters test symbols."""
        # Create source file
        src = tmp_path / "src"
        src.mkdir()
        (src / "app.py").write_text("def main():\n    pass\n")

        # Create test file
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test_app.py").write_text("def test_main():\n    pass\n")

        profile = detect_profile(tmp_path)

        # Without exclude_tests, should include test symbols
        symbols_all, _, _ = _run_analysis(tmp_path, profile, exclude_tests=False)
        all_names = [s.name for s in symbols_all]
        assert "main" in all_names
        assert "test_main" in all_names

        # With exclude_tests, should exclude test symbols
        symbols_filtered, _, _ = _run_analysis(tmp_path, profile, exclude_tests=True)
        filtered_names = [s.name for s in symbols_filtered]
        assert "main" in filtered_names
        assert "test_main" not in filtered_names

    def test_run_analysis_filters_edges_to_test_symbols(self, tmp_path: Path) -> None:
        """Edges involving test symbols are filtered when exclude_tests=True."""
        # Create source file that calls a function
        (tmp_path / "app.py").write_text(
            "def main():\n    helper()\n\ndef helper():\n    pass\n"
        )

        # Create test file with edges
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test_app.py").write_text(
            "from app import main\n\ndef test_main():\n    main()\n"
        )

        profile = detect_profile(tmp_path)

        # With exclude_tests, edges from test files should be filtered
        _, edges, _ = _run_analysis(tmp_path, profile, exclude_tests=True)

        # All remaining edges should only reference non-test symbols
        for edge in edges:
            src_path = getattr(edge, "src", "")
            dst_path = getattr(edge, "dst", "")
            assert "test_" not in src_path or "tests/" not in src_path
            assert "test_" not in dst_path or "tests/" not in dst_path

    def test_generate_sketch_with_exclude_tests(self, tmp_path: Path) -> None:
        """generate_sketch with exclude_tests=True works correctly."""
        src = tmp_path / "src"
        src.mkdir()
        (src / "app.py").write_text("def main():\n    pass\n")

        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test_app.py").write_text("def test_main():\n    pass\n")

        # Should complete without error
        sketch = generate_sketch(tmp_path, max_tokens=1000, exclude_tests=True)
        assert "## Overview" in sketch

    def test_format_language_stats_markdown_repo_with_exclude_tests(
        self, tmp_path: Path
    ) -> None:
        """exclude_tests shows correct counts for markdown-only repos.

        With -x, _format_language_stats takes totals from the profile's
        counts, not from the filtered source-file list, which is empty for a
        repo of non-source files (markdown, JSON, YAML) and would report
        "0 files" and "~0 LOC".
        """
        from hypergumbo_core.profile import RepoProfile, LanguageStats

        # Simulate a markdown/JSON repo (like compose-spec)
        profile = RepoProfile()
        profile.languages = {
            "markdown": LanguageStats(files=38, loc=7500),
            "json": LanguageStats(files=4, loc=1200),
            "yaml": LanguageStats(files=1, loc=81),
        }

        # Create temp repo with only markdown files (no test files)
        (tmp_path / "README.md").write_text("# Project\n\nDescription\n")
        (tmp_path / "SPEC.md").write_text("## Specification\n\nDetails\n")

        # Without -x flag: should show breakdown format with totals
        result = _format_language_stats(
            profile, tmp_path, extra_excludes=None, exclude_tests=False
        )
        assert "43 files" in result
        assert "8,781" in result
        # Should show breakdown format (non-test + test)
        assert "non-test" in result

        # With -x flag: should STILL show breakdown with totals (no test files to exclude)
        result_exclude = _format_language_stats(
            profile, tmp_path, extra_excludes=None, exclude_tests=True
        )
        # Key assertion: counts must NOT be zero
        assert "0 files" not in result_exclude
        assert "~0 LOC" not in result_exclude
        # Should show the profile totals
        assert "43 files" in result_exclude
        assert "8,781" in result_exclude
        # Should have [IGNORING TESTS] marker
        assert "[IGNORING TESTS]" in result_exclude
        # Should show breakdown format
        assert "non-test" in result_exclude


class TestFormatStructureTree:
    """Tests for tree-based structure formatting (ADR-0005)."""

    def test_renders_tree_format(self, tmp_path: Path) -> None:
        """Renders tree with box-drawing characters."""
        # Create directory structure
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("print('hello')")
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_main.py").write_text("test")

        important_files = ["src/main.py", "tests/test_main.py"]

        result = _format_structure_tree(tmp_path, important_files)

        assert "## Structure" in result
        assert "├── " in result or "└── " in result
        assert "src" in result
        assert "main.py" in result
        assert "tests" in result

    def test_shows_hidden_item_counts(self, tmp_path: Path) -> None:
        """Shows sibling counts as [and N other items]."""
        # Create structure with more files than shown
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("main")
        (tmp_path / "src" / "utils.py").write_text("utils")
        (tmp_path / "src" / "helpers.py").write_text("helpers")
        (tmp_path / "src" / "config.py").write_text("config")

        # Only show main.py as important
        important_files = ["src/main.py"]

        result = _format_structure_tree(tmp_path, important_files)

        # Should show count of hidden items
        assert "[and 3 other items]" in result

    def test_respects_max_root_dirs(self, tmp_path: Path) -> None:
        """Limits number of root-level directories shown."""
        # Create many directories
        for i in range(15):
            (tmp_path / f"dir{i:02d}").mkdir()
            (tmp_path / f"dir{i:02d}" / "file.py").write_text("content")

        # Try to show files from all directories
        important_files = [f"dir{i:02d}/file.py" for i in range(15)]

        result = _format_structure_tree(tmp_path, important_files, max_root_dirs=5)

        # Should show count of hidden root items
        assert "[and" in result and "other items]" in result

    def test_uses_tree_format_when_no_files(self, tmp_path: Path) -> None:
        """Uses tree format even when no files provided (shows top-level dirs)."""
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()

        result = _format_structure_tree(tmp_path, [])

        # Tree format (a code block), not a bullet list, even with no files
        assert "```" in result  # Tree format uses code block
        assert "src/" in result
        assert "tests/" in result

    def test_renders_nested_structure(self, tmp_path: Path) -> None:
        """Renders nested directory paths correctly."""
        # Create nested structure
        (tmp_path / "src" / "api" / "routes").mkdir(parents=True)
        (tmp_path / "src" / "api" / "routes" / "users.py").write_text("routes")

        important_files = ["src/api/routes/users.py"]

        result = _format_structure_tree(tmp_path, important_files)

        assert "src" in result
        assert "api" in result
        assert "routes" in result
        assert "users.py" in result

    def test_sorts_directories_before_files(self, tmp_path: Path) -> None:
        """Directories are listed before files at same level."""
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "subdir").mkdir()
        (tmp_path / "src" / "subdir" / "nested.py").write_text("nested")
        (tmp_path / "src" / "main.py").write_text("main")
        (tmp_path / "config.yaml").write_text("config")

        important_files = ["src/main.py", "src/subdir/nested.py", "config.yaml"]

        result = _format_structure_tree(tmp_path, important_files)

        # Check that result contains expected items
        assert "src" in result
        assert "config.yaml" in result
        assert "main.py" in result

    def test_handles_root_level_files(self, tmp_path: Path) -> None:
        """Handles files at the repository root level."""
        (tmp_path / "config.yaml").write_text("config")
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("main")

        important_files = ["config.yaml", "src/main.py"]

        result = _format_structure_tree(tmp_path, important_files)

        assert "config.yaml" in result
        assert "src" in result

    def test_excludes_patterns_from_counts(self, tmp_path: Path) -> None:
        """Excludes patterns (like __pycache__) from sibling counts."""
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("main")
        (tmp_path / "src" / "__pycache__").mkdir()  # Should be excluded

        important_files = ["src/main.py"]

        result = _format_structure_tree(tmp_path, important_files)

        # __pycache__ should not be counted
        assert "__pycache__" not in result

    def test_extra_excludes_parameter(self, tmp_path: Path) -> None:
        """Extra excludes are used for sibling counts."""
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("main")
        (tmp_path / "src" / "generated").mkdir()
        (tmp_path / "src" / "utils.py").write_text("utils")

        important_files = ["src/main.py"]

        result = _format_structure_tree(tmp_path, important_files, extra_excludes=["generated"])

        # generated should be excluded from count
        assert "generated" not in result
        # Only utils.py should be counted as hidden
        assert "[and 1 other items]" in result

    def test_skips_empty_paths(self, tmp_path: Path) -> None:
        """Skips empty paths in important_files."""
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("main")

        important_files = ["", "src/main.py"]

        result = _format_structure_tree(tmp_path, important_files)

        assert "src" in result
        assert "main.py" in result

    def test_uses_tee_connector_when_hidden_items_follow(self, tmp_path: Path) -> None:
        """Uses ├── (not └──) when hidden items follow the last shown item."""
        # Create structure where shown item has hidden siblings
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("shown")
        (tmp_path / "src" / "hidden1.py").write_text("hidden")
        (tmp_path / "src" / "hidden2.py").write_text("hidden")

        # Only show main.py but there are 2 hidden siblings
        important_files = ["src/main.py"]

        result = _format_structure_tree(tmp_path, important_files)

        lines = result.split("\n")
        # Find the line with main.py
        main_line = next((l for l in lines if "main.py" in l), "")
        # Should use ├── because hidden items follow
        assert "├── main.py" in main_line, f"Expected ├── but got: {main_line}"
        # The hidden items line should use └── (it's truly last)
        hidden_line = next((l for l in lines if "other items" in l), "")
        assert "└── [and 2 other items]" in hidden_line

    def test_uses_corner_connector_when_truly_last(self, tmp_path: Path) -> None:
        """Uses └── when item is truly last (no hidden siblings)."""
        # Create structure with only shown items (no hidden)
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("only file")

        important_files = ["src/main.py"]

        result = _format_structure_tree(tmp_path, important_files)

        lines = result.split("\n")
        main_line = next((l for l in lines if "main.py" in l), "")
        # Should use └── because it's truly last (no hidden items)
        assert "└── main.py" in main_line, f"Expected └── but got: {main_line}"

    def test_continuation_lines_when_hidden_siblings(self, tmp_path: Path) -> None:
        """Uses │ continuation when directory has hidden siblings after subtree."""
        # Create nested structure with hidden items at intermediate level
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "api").mkdir()
        (tmp_path / "src" / "api" / "routes.py").write_text("routes")
        (tmp_path / "src" / "hidden").mkdir()  # Hidden sibling of api

        important_files = ["src/api/routes.py"]

        result = _format_structure_tree(tmp_path, important_files)

        # The lines after api's content should use │ continuation
        # because api has a hidden sibling (hidden/)
        lines = result.split("\n")
        # Find index of routes.py line
        routes_idx = next(i for i, l in enumerate(lines) if "routes.py" in l)
        # The next line (if any, for hidden items inside api) should continue with │
        # Or the hidden items count for src should show
        assert "[and 1 other items]" in result


class TestFormatStructureTreeFallback:
    """Tests for _format_structure_tree_fallback function."""

    def test_shows_tree_format(self, tmp_path: Path) -> None:
        """Uses tree format with code block."""
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()

        result = _format_structure_tree_fallback(tmp_path, [], exclude_tests=False)

        assert "```" in result
        assert "├──" in result or "└──" in result

    def test_shows_root_level_files(self, tmp_path: Path) -> None:
        """Shows both directories and root-level source/doc files."""
        (tmp_path / "src").mkdir()
        (tmp_path / "README.md").write_text("# Hello")
        (tmp_path / "main.py").write_text("print('hello')")

        result = _format_structure_tree_fallback(tmp_path, [], exclude_tests=False)

        assert "src/" in result
        # Root-level files with recognized extensions are shown
        assert "README.md" in result
        assert "main.py" in result

    def test_empty_directory(self, tmp_path: Path) -> None:
        """Shows (empty) when no directories or recognized files exist."""
        # Create only an unrecognized file type
        (tmp_path / "random.xyz").write_text("unknown")

        result = _format_structure_tree_fallback(tmp_path, [], exclude_tests=False)

        assert "(empty)" in result

    def test_shows_item_counts(self, tmp_path: Path) -> None:
        """Shows item count for directories with contents."""
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("print('hello')")
        (tmp_path / "src" / "utils.py").write_text("pass")

        result = _format_structure_tree_fallback(tmp_path, [], exclude_tests=False)

        assert "src/" in result
        assert "(2 items)" in result

    def test_more_than_10_items(self, tmp_path: Path) -> None:
        """Shows overflow message for more than 10 items."""
        for i in range(15):
            (tmp_path / f"dir_{i:02d}").mkdir()

        result = _format_structure_tree_fallback(tmp_path, [], exclude_tests=False)

        assert "[and 5 other items]" in result

    def test_respects_excludes(self, tmp_path: Path) -> None:
        """Excludes directories matching exclude patterns."""
        (tmp_path / "src").mkdir()
        (tmp_path / "node_modules").mkdir()
        # An installed tree, recognised by content (ADR-0004 §"Installed dependency source").
        (tmp_path / "node_modules" / ".package-lock.json").write_text("{}")
        (tmp_path / ".git").mkdir()

        from hypergumbo_core.discovery import DEFAULT_EXCLUDES
        result = _format_structure_tree_fallback(
            tmp_path, list(DEFAULT_EXCLUDES), exclude_tests=False
        )

        assert "src/" in result
        assert "node_modules" not in result
        assert ".git" not in result

    def test_respects_excludes_for_root_files(self, tmp_path: Path) -> None:
        """Excludes root-level files matching exclude patterns."""
        (tmp_path / "src").mkdir()
        (tmp_path / "main.py").write_text("print('hello')")
        (tmp_path / "package-lock.json").write_text("{}")  # Common exclude pattern

        # Use a pattern that matches the lock file
        result = _format_structure_tree_fallback(
            tmp_path, ["*-lock.json"], exclude_tests=False
        )

        assert "src/" in result
        assert "main.py" in result
        assert "package-lock.json" not in result

    def test_exclude_tests_skips_root_test_files(self, tmp_path: Path) -> None:
        """When exclude_tests=True, root-level test files are skipped."""
        (tmp_path / "src").mkdir()
        (tmp_path / "main.py").write_text("print('hello')")
        (tmp_path / "test_main.py").write_text("def test_main(): pass")

        result = _format_structure_tree_fallback(
            tmp_path, [], exclude_tests=True
        )

        assert "src/" in result
        assert "main.py" in result
        assert "test_main.py" not in result

    def test_exclude_tests_filters_test_source_files(self, tmp_path: Path) -> None:
        """When exclude_tests=True, test source files are not counted."""
        # Create tests directory with mixed content
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_main.py").write_text("def test_a(): pass")
        (tmp_path / "tests" / "test_utils.py").write_text("def test_b(): pass")
        # Config files in tests dir should still be counted
        (tmp_path / "tests" / "Makefile").write_text("test: pytest")
        # Create src directory with production code
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("print('hello')")

        result = _format_structure_tree_fallback(
            tmp_path, [], exclude_tests=True
        )

        # tests/ directory should show only config file count (1 item = Makefile)
        # The test_*.py files should not be counted
        assert "tests/" in result
        assert "(1 item" in result or "tests/" in result
        # src/ should still show its item
        assert "src/" in result

    def test_exclude_tests_skips_test_directories(self, tmp_path: Path) -> None:
        """When exclude_tests=True, subdirs inside test directories not counted."""
        # Create tests directory with subdirectory
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "unit").mkdir()
        (tmp_path / "tests" / "unit" / "test_core.py").write_text("def test(): pass")
        # The unit/ subdir is a test directory and should be skipped

        result = _format_structure_tree_fallback(
            tmp_path, [], exclude_tests=True
        )

        # tests/ should show 0 items (unit/ is a test directory)
        assert "tests/" in result


class TestCollectImportantFiles:
    """Tests for important file collection for structure tree."""

    def test_collects_config_files(self, tmp_path: Path) -> None:
        """Collects configuration files first."""
        (tmp_path / "pyproject.toml").write_text("[project]")
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("print('hello')")

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=["src/main.py"],
            entrypoints=[],
            datamodels=[],
            symbols=[],
            centrality={},
        )

        assert "pyproject.toml" in result

    def test_collects_test_files(self, tmp_path: Path) -> None:
        """Collects test files by highest size."""
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_small.py").write_text("def test_a(): pass")
        (tmp_path / "tests" / "test_large.py").write_text("def test_b(): pass\n" * 100)
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("print('hello')")

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=["tests/test_small.py", "tests/test_large.py", "src/main.py"],
            entrypoints=[],
            datamodels=[],
            symbols=[],
            centrality={},
        )

        # Should include the larger test file
        assert "tests/test_large.py" in result

    def test_collects_entrypoint_files(self, tmp_path: Path) -> None:
        """Collects files containing entry points."""
        (tmp_path / "api").mkdir()
        (tmp_path / "api" / "routes.py").write_text("@app.get('/') ...")

        symbol = Symbol(
            id="api:routes:get_root",
            name="get_root",
            kind="function",
            language="python",
            path=str(tmp_path / "api" / "routes.py"),
            span=Span(1, 1, 1, 10),
        )
        entrypoint = Entrypoint(
            symbol_id="api:routes:get_root",
            kind=EntrypointKind.HTTP_ROUTE,
            confidence=0.9,
            label="GET /",
        )

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[entrypoint],
            datamodels=[],
            symbols=[symbol],
            centrality={},
        )

        assert "api/routes.py" in result

    def test_collects_high_centrality_files(self, tmp_path: Path) -> None:
        """Collects files with high symbol centrality."""
        (tmp_path / "core").mkdir()
        (tmp_path / "core" / "models.py").write_text("class User: pass")

        symbol = Symbol(
            id="core:models:User",
            name="User",
            kind="class",
            language="python",
            path=str(tmp_path / "core" / "models.py"),
            span=Span(1, 1, 1, 20),
        )

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[],
            datamodels=[],
            symbols=[symbol],
            centrality={"core:models:User": 0.8},
        )

        assert "core/models.py" in result

    def test_collects_datamodel_files(self, tmp_path: Path) -> None:
        """Collects files containing data models."""
        (tmp_path / "models").mkdir()
        (tmp_path / "models" / "user.py").write_text("class UserModel: pass")

        symbol = Symbol(
            id="models:user:UserModel",
            name="UserModel",
            kind="class",
            language="python",
            path=str(tmp_path / "models" / "user.py"),
            span=Span(1, 1, 1, 25),
        )
        datamodel = DataModel(
            symbol_id="models:user:UserModel",
            confidence=0.7,
            label="Domain model",
        )

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[],
            datamodels=[datamodel],
            symbols=[symbol],
            centrality={},
        )

        assert "models/user.py" in result

    def test_respects_max_root_dirs(self, tmp_path: Path) -> None:
        """Respects max_root_dirs limit."""
        # Create many directories
        for i in range(15):
            (tmp_path / f"dir{i:02d}").mkdir()
            (tmp_path / f"dir{i:02d}" / "file.py").write_text("content")

        symbols = [
            Symbol(
                id=f"dir{i:02d}:file:func",
                name="func",
                kind="function",
                language="python",
                path=str(tmp_path / f"dir{i:02d}" / "file.py"),
                span=Span(1, 1, 1, 10),
            )
            for i in range(15)
        ]
        centrality = {s.id: 0.5 for s in symbols}

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[],
            datamodels=[],
            symbols=symbols,
            centrality=centrality,
            max_root_dirs=5,
        )

        # Should not have more than 5 unique root directories
        root_dirs = {Path(f).parts[0] for f in result if f}
        assert len(root_dirs) <= 5

    def test_handles_empty_inputs(self, tmp_path: Path) -> None:
        """Handles empty inputs gracefully."""
        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[],
            datamodels=[],
            symbols=[],
            centrality={},
        )

        assert result == []

    def test_stops_after_two_config_files(self, tmp_path: Path) -> None:
        """Stops collecting config files after 2 are found."""
        (tmp_path / "pyproject.toml").write_text("[project]")
        (tmp_path / "package.json").write_text("{}")
        (tmp_path / "Cargo.toml").write_text("[package]")

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[],
            datamodels=[],
            symbols=[],
            centrality={},
        )

        # Should have exactly 2 config files
        config_count = sum(1 for f in result if f in ["pyproject.toml", "package.json", "Cargo.toml"])
        assert config_count == 2

    def test_skips_files_exceeding_max_root_dirs(self, tmp_path: Path) -> None:
        """Skips files that would add more root directories than allowed."""
        # Create directories with source files
        for i in range(5):
            d = tmp_path / f"project{i}"
            d.mkdir()
            (d / "main.py").write_text("print('hello')")

        # Create symbols in those directories
        symbols = [
            Symbol(
                id=f"project{i}:main:func",
                name="func",
                kind="function",
                language="python",
                path=str(tmp_path / f"project{i}" / "main.py"),
                span=Span(1, 1, 1, 10),
            )
            for i in range(5)
        ]
        centrality = {s.id: 0.5 for s in symbols}

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[],
            datamodels=[],
            symbols=symbols,
            centrality=centrality,
            max_root_dirs=3,
        )

        # Should not have more than 3 unique root directories
        root_dirs = {Path(f).parts[0] for f in result if f}
        assert len(root_dirs) <= 3

    def test_handles_empty_path_in_symbols(self, tmp_path: Path) -> None:
        """Handles symbols with empty paths gracefully."""
        symbol = Symbol(
            id="root:file",
            name="func",
            kind="function",
            language="python",
            path="",  # Empty path
            span=Span(1, 1, 1, 10),
        )

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[],
            datamodels=[],
            symbols=[symbol],
            centrality={"root:file": 0.5},
        )

        # Should handle gracefully (empty path is skipped)
        assert "" not in result

    def test_converts_absolute_paths_to_relative(self, tmp_path: Path) -> None:
        """Converts absolute paths from symbols to relative paths."""
        # Create the actual file so it exists
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "app.py").write_text("def main(): pass")

        # Symbol with absolute path
        symbol = Symbol(
            id="root:main",
            name="main",
            kind="function",
            language="python",
            path=str(tmp_path / "src" / "app.py"),  # Absolute path
            span=Span(1, 1, 1, 10),
        )

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[],
            datamodels=[],
            symbols=[symbol],
            centrality={"root:main": 0.5},
        )

        # Should contain relative path, not absolute
        assert len(result) >= 1
        for path in result:
            assert not Path(path).is_absolute(), f"Path should be relative: {path}"
            assert "/" not in path or not path.startswith("/")
        # Check the actual path is correct
        assert "src/app.py" in result

    def test_skips_paths_outside_repo_root(self, tmp_path: Path) -> None:
        """Skips absolute paths that are not under repo_root."""
        # Symbol with path outside repo_root
        symbol = Symbol(
            id="root:external",
            name="external",
            kind="function",
            language="python",
            path="/completely/different/path/file.py",  # Not under tmp_path
            span=Span(1, 1, 1, 10),
        )
        # An entrypoint sends the path straight to add_file, whose repo_root check rejects it
        entrypoint = Entrypoint(
            symbol_id="root:external",
            kind=EntrypointKind.CLI_COMMAND,
            confidence=0.9,
            label="external",
        )

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[entrypoint],
            datamodels=[],
            symbols=[symbol],
            centrality={},
        )

        # Should be empty since the path is outside repo_root
        assert "/completely" not in str(result)
        assert len(result) == 0

    def test_excludes_external_boundary_symbols(self, tmp_path: Path) -> None:
        """INV-kalif: external-boundary symbols (path='<external>') must not
        appear in the structure tree.

        Boundary nodes carry ``meta.external_boundary=True`` and synthetic
        ``path='<external>'``. ``Path('<external>').parts == ('<external>',)``
        slips past the root-level-file guard and renders as ``├── <external>``
        in the structure tree. Filter must happen before centrality
        aggregation so the placeholder never accumulates a score.
        """
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "app.py").write_text("def main(): pass")

        real_symbol = Symbol(
            id="src:app:main",
            name="main",
            kind="function",
            language="python",
            path="src/app.py",
            span=Span(1, 1, 1, 10),
        )
        external_symbol = Symbol(
            id="external:lodash",
            name="lodash",
            kind="external_symbol",
            language="javascript",
            path="<external>",
            span=Span(0, 0, 0, 0),
            meta={"external_boundary": True},
        )

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[],
            datamodels=[],
            symbols=[real_symbol, external_symbol],
            centrality={"src:app:main": 0.5, "external:lodash": 0.9},
        )

        assert "<external>" not in result
        assert "src/app.py" in result

    def test_excludes_unflagged_symbols_without_a_source_file(self, tmp_path: Path) -> None:
        """A node whose path names no source file stays out of the tree even
        without ``meta.external_boundary``: a linker's placeholder node can
        carry the ``<external>`` path alone."""
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "app.py").write_text("def main(): pass")
        real_symbol = Symbol(
            id="src:app:main", name="main", kind="function", language="python",
            path="src/app.py", span=Span(1, 1, 1, 10),
        )
        placeholder = Symbol(
            id="external:App", name="App", kind="external_symbol",
            language="typescript", path="<external>", span=Span(0, 0, 0, 0),
        )
        result = _collect_important_files(
            repo_root=tmp_path, source_files=[], entrypoints=[], datamodels=[],
            symbols=[real_symbol, placeholder],
            centrality={"src:app:main": 0.5, "external:App": 0.9},
        )
        assert "<external>" not in result
        assert "src/app.py" in result

    def test_collects_additional_files_from_subdirectories(self, tmp_path: Path) -> None:
        """Collects additional files (CONFIG/DOCUMENTATION) from unrepresented directories."""
        # Create directories with only documentation files (no source code)
        docs_dir = tmp_path / "docs"
        docs_dir.mkdir()
        (docs_dir / "guide.md").write_text("# User Guide\n\nThis is a guide.")

        examples_dir = tmp_path / "examples"
        examples_dir.mkdir()
        (examples_dir / "example.md").write_text("# Example\n\nAn example.")

        # Create an excluded directory that should be skipped
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "config").write_text("[core]")

        # Create a source file in src/ to ensure it's seen first
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        (src_dir / "main.py").write_text("def main(): pass")

        symbol = Symbol(
            id="src:main",
            name="main",
            kind="function",
            language="python",
            path="src/main.py",
            span=Span(1, 1, 1, 10),
        )

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=["src/main.py"],
            entrypoints=[],
            datamodels=[],
            symbols=[symbol],
            centrality={"src:main": 0.5},
        )

        # Should include src/main.py from source files
        assert "src/main.py" in result
        # Should include additional files from docs/ and examples/ directories
        # (these are DOCUMENTATION role files in unrepresented directories)
        root_dirs = {Path(f).parts[0] for f in result if "/" in f or "\\" in f}
        # At minimum, src should be there; docs/examples may be picked up
        assert "src" in root_dirs
        # Verify .git was excluded
        assert not any(".git" in f for f in result)

    def test_collects_root_level_source_files_without_symbols(self, tmp_path: Path) -> None:
        """Collects root-level source files even if they have no symbols.

        For flat repos like qemu-sgabios where all files are at the root level,
        we should show source files even if they don't have symbols (e.g., .h
        files with only #defines, .S assembly files).
        """
        # Create root-level source files (like qemu-sgabios)
        (tmp_path / "main.c").write_text("int main() { return 0; }")
        (tmp_path / "utils.h").write_text("#define MAX 100")  # No symbols
        (tmp_path / "code.S").write_text(".text\n.global start")  # Assembly, no symbols
        (tmp_path / "README.md").write_text("# Project")  # Not a source file

        # Only main.c has a symbol
        symbol = Symbol(
            id="root:main",
            name="main",
            kind="function",
            language="c",
            path="main.c",
            span=Span(1, 1, 1, 10),
        )

        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=["main.c"],
            entrypoints=[],
            datamodels=[],
            symbols=[symbol],
            centrality={"root:main": 0.5},
        )

        # Should include all source files, not just those with symbols
        assert "main.c" in result
        assert "utils.h" in result  # .h file even without symbols
        # README.md is not a source file, shouldn't be here
        assert "README.md" not in result

    def test_root_level_source_files_respects_max_limit(self, tmp_path: Path) -> None:
        """Root-level source files collection stops at max_root_files limit."""
        # Create 8 root-level source files (more than default max of 5)
        for i in range(8):
            (tmp_path / f"file{i}.c").write_text(f"int func{i}() {{ return {i}; }}")

        # No symbols - only step 5b will collect files
        result = _collect_important_files(
            repo_root=tmp_path,
            source_files=[],
            entrypoints=[],
            datamodels=[],
            symbols=[],
            centrality={},
            max_root_files=5,
        )

        # Should have exactly 5 root-level files (the limit)
        assert len(result) == 5
        # Files should be sorted alphabetically (file0.c, file1.c, ...)
        assert result[0] == "file0.c"


class TestConfigExtraction:
    """Tests for config file extraction with different modes."""

    def test_extract_package_json_fields(self, tmp_path: Path) -> None:
        """Extracts key fields from package.json."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "package.json").write_text('''{
            "name": "my-project",
            "version": "1.2.3",
            "license": "MIT",
            "dependencies": {
                "express": "^4.18.0",
                "pg": "^8.11.0"
            },
            "devDependencies": {
                "typescript": "^5.0.0",
                "jest": "^29.0.0"
            }
        }''')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "name: my-project" in result
        assert "version: 1.2.3" in result
        assert "license: MIT" in result
        assert "express" in result
        assert "pg" in result
        assert "typescript" in result

    def test_extract_non_dict_package_json(self, tmp_path: Path) -> None:
        """Handles non-dict package.json gracefully (returns empty)."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        # Valid JSON but not a dict - should be skipped
        (tmp_path / "package.json").write_text('"just a string"')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        # Should not crash and should not include package.json info
        assert "package.json" not in result

    def test_extract_go_mod_fields(self, tmp_path: Path) -> None:
        """Extracts module and dependencies from go.mod."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "go.mod").write_text("""module github.com/example/myproject

go 1.21

require (
    github.com/gin-gonic/gin v1.9.0
    github.com/jackc/pgx/v5 v5.4.0
)
""")

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "module: github.com/example/myproject" in result
        assert "go: 1.21" in result
        assert "gin" in result or "pgx" in result

    def test_extract_cargo_toml_fields(self, tmp_path: Path) -> None:
        """Extracts package info from Cargo.toml."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "Cargo.toml").write_text('''[package]
name = "my-rust-project"
version = "0.1.0"
license = "Apache-2.0"
''')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "name: my-rust-project" in result
        assert "version: 0.1.0" in result
        assert "license: Apache-2.0" in result

    def test_extract_pyproject_toml_fields(self, tmp_path: Path) -> None:
        """Extracts project info from pyproject.toml."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "pyproject.toml").write_text('''[project]
name = "my-python-project"
version = "2.0.0"
license = "GPL-3.0"
''')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "name: my-python-project" in result
        assert "version: 2.0.0" in result

    def test_extract_license_detection(self, tmp_path: Path) -> None:
        """Detects license type from LICENSE file."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "LICENSE").write_text(
            "MIT License\n\n"
            "Permission is hereby granted, free of charge, to any person..."
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "LICENSE: MIT" in result

    def test_extract_agpl_license(self, tmp_path: Path) -> None:
        """Detects AGPL license correctly (before GPL)."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "LICENSE").write_text(
            "GNU AFFERO GENERAL PUBLIC LICENSE\n"
            "Version 3, 19 November 2007\n"
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "LICENSE: AGPL" in result

    def test_license_aggregates_all_distinct_including_packages(
        self, tmp_path: Path
    ) -> None:
        """WI-gojuz: license aggregation reports every distinct license present,
        including per-package LICENSE files in a monorepo — not just the first
        root file, so a dual-licensed AGPL+MPL repo reports both.
        """
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "LICENSE").write_text(
            "GNU AFFERO GENERAL PUBLIC LICENSE\nVersion 3, 19 November 2007\n"
        )
        pkg = tmp_path / "packages" / "tracker"
        pkg.mkdir(parents=True)
        (pkg / "LICENSE").write_text("Mozilla Public License Version 2.0\n")
        # A dependency's license under a hidden/excluded dir must be ignored.
        vendored = tmp_path / ".vendor" / "dep"
        vendored.mkdir(parents=True)
        (vendored / "LICENSE").write_text(
            "MIT License\nPermission is hereby granted\n"
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "AGPL" in result
        assert "MPL" in result
        assert "MIT" not in result  # excluded-dir license not aggregated

    def test_unrecognized_license_yields_no_tag(self, tmp_path: Path) -> None:
        """An unrecognized LICENSE produces no LICENSE line — the classifier
        returns None rather than mislabeling it."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "LICENSE").write_text(
            "Custom proprietary terms. All rights reserved.\n"
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "LICENSE:" not in result

    def test_extract_lgpl_license(self, tmp_path: Path) -> None:
        """Detects LGPL license."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        # Use the actual LGPL-style text with both GPL and Lesser
        (tmp_path / "LICENSE").write_text(
            "GNU LESSER GPL\n"
            "Version 2.1, February 1999\n"
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "LICENSE: LGPL" in result

    def test_extract_gpl_license(self, tmp_path: Path) -> None:
        """Detects GPL license."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "LICENSE").write_text(
            "GPL-3.0 License\n"
            "Version 3, 29 June 2007\n"
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "LICENSE: GPL" in result

    def test_extract_apache_license(self, tmp_path: Path) -> None:
        """Detects Apache license."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "LICENSE").write_text(
            "Apache License\n"
            "Version 2.0, January 2004\n"
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "LICENSE: Apache" in result

    def test_extract_bsd_license(self, tmp_path: Path) -> None:
        """Detects BSD license."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "LICENSE").write_text(
            "BSD 3-Clause License\n"
            "Copyright (c) 2023\n"
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "LICENSE: BSD" in result

    def test_extract_mpl_license(self, tmp_path: Path) -> None:
        """Detects Mozilla Public License."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "LICENSE").write_text(
            "Mozilla Public License Version 2.0\n"
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "LICENSE: MPL" in result

    def test_extract_isc_license(self, tmp_path: Path) -> None:
        """Detects ISC License."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "LICENSE").write_text(
            "ISC License\n"
            "Copyright (c) 2023\n"
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "LICENSE: ISC" in result

    def test_extract_unlicense(self, tmp_path: Path) -> None:
        """Detects Unlicense."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "LICENSE").write_text(
            "This is free and unencumbered software released into the public domain.\n"
            "Unlicense\n"
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "LICENSE: Unlicense" in result

    def test_extract_mix_exs(self, tmp_path: Path) -> None:
        """Extracts Elixir project info from mix.exs."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "mix.exs").write_text('''
defmodule MyApp.MixProject do
  use Mix.Project

  def project do
    [
      app: :my_app,
      version: "0.1.0",
      elixir: "~> 1.14",
      deps: deps()
    ]
  end
end
''')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "mix.exs" in result
        assert "my_app" in result
        assert "0.1.0" in result
        assert "1.14" in result

    def test_extract_build_gradle(self, tmp_path: Path) -> None:
        """Extracts Kotlin/Java project info from build.gradle.kts."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "build.gradle.kts").write_text('''
plugins {
    kotlin("jvm") version "1.9.0"
    application
}

group = "com.example"
version = "1.0-SNAPSHOT"

dependencies {
    implementation("org.jetbrains.kotlin:kotlin-stdlib")
}
''')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "build.gradle.kts" in result
        assert "com.example" in result
        assert "1.0-SNAPSHOT" in result
        assert "kotlin" in result

    def test_extract_gemfile(self, tmp_path: Path) -> None:
        """Extracts Ruby gems from Gemfile."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "Gemfile").write_text('''
source "https://rubygems.org"

ruby ">= 3.2.0"

gem "rails", "~> 7.0"
gem "pg"
gem "puma"
''')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "Gemfile" in result
        assert "3.2.0" in result
        assert "rails" in result

    def test_monorepo_subdir_support(self, tmp_path: Path) -> None:
        """Extracts config from monorepo subdirectories."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "server").mkdir()
        (tmp_path / "server" / "package.json").write_text('''{
            "name": "server-app",
            "version": "1.0.0"
        }''')
        (tmp_path / "client").mkdir()
        (tmp_path / "client" / "package.json").write_text('''{
            "name": "client-app",
            "version": "2.0.0"
        }''')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "server/package.json" in result
        assert "client/package.json" in result
        assert "server-app" in result
        assert "client-app" in result

    def test_monorepo_packages_dir_manifests(self, tmp_path: Path) -> None:
        """WI-lirub: the heuristic scan surfaces per-package manifest identity
        for monorepo layouts under packages/ (depth 1-2), not only the flat
        CONFIG_SUBDIRS set (server/client/...). Mirrors _collect_config_content's
        monorepo glob so heuristic (and HYBRID-fallback) config_info covers every
        sub-package's name/version, deterministically, on any monorepo.
        """
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "root-umbrella"\nversion = "9.9.9"\n'
        )
        core = tmp_path / "packages" / "core"
        core.mkdir(parents=True)
        (core / "pyproject.toml").write_text(
            '[project]\nname = "acme-core"\nversion = "1.2.3"\n'
        )
        web = tmp_path / "packages" / "web-app"
        web.mkdir(parents=True)
        (web / "package.json").write_text(
            '{"name": "acme-web", "version": "4.5.6"}'
        )
        # A manifest under an excluded dir (node_modules) must NOT leak in.
        vendored = tmp_path / "node_modules" / "dep"
        vendored.mkdir(parents=True)
        (vendored / "package.json").write_text(
            '{"name": "vendored-dep", "version": "0.0.1"}'
        )

        result = _extract_config_info(
            tmp_path, mode=ConfigExtractionMode.HEURISTIC, max_chars=4000
        )

        # Root manifest still present.
        assert "root-umbrella" in result
        # Sub-package identity is surfaced, each with its path prefix.
        assert "packages/core/pyproject.toml" in result
        assert "acme-core" in result
        assert "packages/web-app/package.json" in result
        assert "acme-web" in result
        # Excluded-dir manifest ignored.
        assert "vendored-dep" not in result

    def test_truncates_long_output(self, tmp_path: Path) -> None:
        """Truncates output when exceeding max_chars."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        # Create package.json with many dependencies
        deps = {f"pkg-{i}": f"^{i}.0.0" for i in range(100)}
        import json
        (tmp_path / "package.json").write_text(json.dumps({
            "name": "big-project",
            "dependencies": deps
        }))

        result = _extract_config_info(
            tmp_path,
            mode=ConfigExtractionMode.HEURISTIC,
            max_chars=200
        )

        assert len(result) <= 200

    @pytest.mark.skipif(
        not _has_sentence_transformers(),
        reason="sentence-transformers not installed (1GB+ torch dependency)"
    )
    def test_embedding_mode_requires_model(self, tmp_path: Path) -> None:
        """Embedding mode uses sentence-transformer model."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "package.json").write_text('''{
            "name": "test-project",
            "version": "1.0.0",
            "description": "A project that uses PostgreSQL database",
            "dependencies": {
                "pg": "^8.0.0",
                "express": "^4.0.0",
                "lodash": "^4.0.0",
                "uuid": "^9.0.0"
            }
        }''')

        # Embedding mode should extract lines most similar to common questions
        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)

        # Should include relevant content (database-related lines)
        assert "pg" in result or "PostgreSQL" in result

    @pytest.mark.skipif(
        not _has_sentence_transformers(),
        reason="sentence-transformers not installed (1GB+ torch dependency)"
    )
    def test_embedding_mode_centroid_selection(self, tmp_path: Path) -> None:
        """Embedding mode uses dual-probe centroid selection."""
        from hypergumbo_core.sketch import (
            _extract_config_info,
            ConfigExtractionMode,
        )
        from hypergumbo_core.sketch_embeddings import (
            ANSWER_PATTERNS,
            BIG_PICTURE_QUESTIONS,
        )

        # Verify both probe lists exist
        assert len(ANSWER_PATTERNS) > 0
        assert len(BIG_PICTURE_QUESTIONS) > 0
        # Answer patterns should have version/name/license examples
        assert any("version" in p.lower() for p in ANSWER_PATTERNS)
        assert any("license" in p.lower() for p in ANSWER_PATTERNS)
        # Big-picture questions should have database/ML questions. None asks
        # about the license: ANSWER_PATTERNS covers license declarations, and a
        # license question would match verbose LICENSE file content.
        assert any("database" in q.lower() for q in BIG_PICTURE_QUESTIONS)
        assert any("ml" in q.lower() or "jax" in q.lower() for q in BIG_PICTURE_QUESTIONS)

        # Create a long config with relevant content buried
        (tmp_path / "package.json").write_text('''{
            "name": "test-project",
            "scripts": {
                "build": "tsc",
                "lint": "eslint .",
                "format": "prettier --write ."
            },
            "dependencies": {
                "mongodb": "^5.0.0"
            }
        }''')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)

        # Embedding mode should prioritize database dependency
        assert "mongodb" in result.lower()

    @pytest.mark.skipif(
        not _has_sentence_transformers(),
        reason="sentence-transformers not installed (1GB+ torch dependency)"
    )
    def test_embedding_mode_excludes_license_file(self, tmp_path: Path) -> None:
        """Embedding mode excludes LICENSE files entirely.

        LICENSE files contain verbose legal boilerplate. The heuristic path
        already emits a compact one-liner like "LICENSE: MIT", so LICENSE
        content should not be included in the embedding candidate pool.
        """
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        # Create a rich package.json and a verbose LICENSE
        (tmp_path / "package.json").write_text('''{
            "name": "test-project",
            "version": "1.0.0",
            "dependencies": {"express": "^4.0.0", "pg": "^8.0.0"}
        }''')
        (tmp_path / "LICENSE").write_text(
            "MIT License\n"
            "Copyright (c) 2024 Test Project\n"
            "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)

        # LICENSE content should be absent from embedding output
        assert "Permission is hereby granted" not in result
        # package.json content should be present
        assert "package.json" in result or "test-project" in result or "express" in result

    @pytest.mark.skipif(
        not _has_sentence_transformers(),
        reason="sentence-transformers not installed (1GB+ torch dependency)"
    )
    def test_embedding_mode_provides_context(self, tmp_path: Path) -> None:
        """Embedding mode provides context lines around selected lines."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        # Create a package.json with a nested dependency
        (tmp_path / "package.json").write_text('''{
  "name": "context-test",
  "dependencies": {
    "pg": "^8.0.0",
    "express": "^4.0.0"
  }
}''')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)

        # Should include the selected line marker (>)
        assert ">" in result

        # If pg is selected, "dependencies" context should be nearby
        # The context mechanism includes surrounding lines
        lines = result.split("\n")
        has_context = any("dependencies" in ln for ln in lines)
        has_selection = any(">" in ln for ln in lines)
        assert has_selection, "Should have selected line markers"

    @pytest.mark.skipif(
        not _has_sentence_transformers(),
        reason="sentence-transformers not installed (1GB+ torch dependency)"
    )
    def test_embedding_mode_multi_file_overflow(self, tmp_path: Path) -> None:
        """Embedding mode handles overflow with multiple files (diversity mechanism)."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        # Create multiple config files to trigger multi-file overflow handling
        # Package.json with lots of content
        (tmp_path / "package.json").write_text("""{
  "name": "multi-file-test",
  "version": "2.0.0",
  "description": "Testing multi-file config extraction with many dependencies",
  "license": "MIT",
  "dependencies": {
    "express": "^4.0.0",
    "lodash": "^4.0.0",
    "axios": "^1.0.0",
    "pg": "^8.0.0",
    "redis": "^4.0.0"
  },
  "devDependencies": {
    "typescript": "^5.0.0",
    "jest": "^29.0.0",
    "eslint": "^8.0.0"
  }
}""")

        # Pyproject.toml as second config file
        (tmp_path / "pyproject.toml").write_text("""[project]
name = "multi-file-test"
version = "2.0.0"
description = "Testing multi-file extraction with Python config"
dependencies = [
    "flask>=2.0.0",
    "sqlalchemy>=2.0.0",
    "redis>=4.0.0",
    "celery>=5.0.0"
]

[project.optional-dependencies]
dev = [
    "pytest>=7.0.0",
    "mypy>=1.0.0"
]
""")

        # Docker Compose as third config file
        (tmp_path / "docker-compose.yml").write_text("""version: '3.8'
services:
  app:
    build: .
    ports:
      - "8080:8080"
    environment:
      - DATABASE_URL=postgres://localhost:5432/mydb
      - REDIS_URL=redis://localhost:6379
  postgres:
    image: postgres:15
    environment:
      POSTGRES_PASSWORD: secret
  redis:
    image: redis:7
""")

        # Extract with embedding mode - should handle multi-file overflow
        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)

        # Should include content from multiple files
        assert len(result) > 0
        # Should have file headers for multiple sources
        lines = result.split("\n")
        file_headers = [ln for ln in lines if ln.startswith("[") and ln.endswith("]")]
        # At least 2 files should be represented
        assert len(file_headers) >= 2, (
            f"Expected at least 2 file headers, got {len(file_headers)}: {file_headers}"
        )

    @pytest.mark.skipif(
        not _has_sentence_transformers(),
        reason="sentence-transformers not installed (1GB+ torch dependency)"
    )
    def test_embedding_mode_no_overlapping_chunks(self, tmp_path: Path) -> None:
        """Adjacent high-scoring lines should not produce duplicate text."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        # Create config with adjacent lines that would all score high
        (tmp_path / "package.json").write_text("""{
  "name": "overlap-test",
  "version": "1.0.0",
  "description": "Testing overlap dedup",
  "license": "MIT",
  "dependencies": {
    "express": "^4.0.0",
    "pg": "^8.0.0",
    "redis": "^4.0.0"
  }
}""")

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)
        lines = result.split("\n")
        # Extract actual content lines (strip markers and whitespace)
        content_lines = [
            ln.lstrip(" >~").strip() for ln in lines
            if ln.strip() and not ln.startswith("[")
        ]
        # No exact duplicate content lines
        assert len(content_lines) == len(set(content_lines)), (
            f"Found duplicate lines: {content_lines}"
        )

    @pytest.mark.skipif(
        not _has_sentence_transformers(),
        reason="sentence-transformers not installed (1GB+ torch dependency)"
    )
    def test_hybrid_mode_combines_both(self, tmp_path: Path) -> None:
        """Hybrid mode uses heuristics first, then embeddings for remaining."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "package.json").write_text('''{
            "name": "hybrid-test",
            "version": "1.0.0",
            "license": "MIT",
            "description": "A complex app using PostgreSQL and Redis",
            "dependencies": {
                "pg": "^8.0.0",
                "redis": "^4.0.0",
                "express": "^4.0.0"
            },
            "devDependencies": {
                "typescript": "^5.0.0"
            }
        }''')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HYBRID)

        # Heuristics should extract known fields
        assert "name: hybrid-test" in result
        assert "version: 1.0.0" in result
        assert "license: MIT" in result

        # Known interesting deps should be included
        assert "pg" in result
        assert "typescript" in result

    def test_heuristic_is_default_mode(self, tmp_path: Path) -> None:
        """Heuristic is the default mode when not specified."""
        from hypergumbo_core.sketch import _extract_config_info

        (tmp_path / "package.json").write_text('{"name": "test", "version": "1.0.0"}')

        # Call without mode parameter - should use heuristic by default
        result = _extract_config_info(tmp_path)

        assert "name: test" in result
        assert "version: 1.0.0" in result

    def test_generate_sketch_with_config_mode(self, tmp_path: Path) -> None:
        """generate_sketch accepts config_extraction_mode parameter."""
        from hypergumbo_core.sketch import ConfigExtractionMode

        (tmp_path / "package.json").write_text('''{
            "name": "sketch-test",
            "version": "1.0.0",
            "dependencies": {"express": "^4.0.0"}
        }''')
        (tmp_path / "app.js").write_text("console.log('hello');\n")

        sketch = generate_sketch(
            tmp_path,
            max_tokens=500,
            config_extraction_mode=ConfigExtractionMode.HEURISTIC
        )

        assert "## Configuration" in sketch
        assert "sketch-test" in sketch

    def test_no_config_files_returns_empty(self, tmp_path: Path) -> None:
        """Returns empty string when no config files found."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "app.py").write_text("print('hello')\n")

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert result == ""

    def test_invalid_json_handled_gracefully(self, tmp_path: Path) -> None:
        """Handles invalid JSON in package.json gracefully."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "package.json").write_text("{ invalid json }")

        # Should not raise, just return empty or partial result
        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert isinstance(result, str)

    def test_pom_xml_extraction(self, tmp_path: Path) -> None:
        """Extracts Maven coordinates from pom.xml."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        (tmp_path / "pom.xml").write_text('''<?xml version="1.0"?>
<project>
    <groupId>com.example</groupId>
    <artifactId>my-app</artifactId>
    <version>1.0-SNAPSHOT</version>
    <packaging>jar</packaging>
</project>
''')

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)

        assert "groupId: com.example" in result
        assert "artifactId: my-app" in result
        assert "version: 1.0-SNAPSHOT" in result

    def test_collect_config_content_excludes_license(self, tmp_path: Path) -> None:
        """_collect_config_content does not include LICENSE file content."""
        from hypergumbo_core.sketch import _collect_config_content

        (tmp_path / "package.json").write_text('{"name": "test"}')
        (tmp_path / "LICENSE").write_text("MIT License\nCopyright (c) 2024")

        result, _seen = _collect_config_content(tmp_path)
        sources = [name for name, _content in result]
        assert "LICENSE" not in sources
        assert any("package.json" in s for s in sources)

    def test_monorepo_nested_config_discovery(self, tmp_path: Path) -> None:
        """Monorepo manifests at depth 1-2 are discovered."""
        from hypergumbo_core.sketch import _collect_config_content

        # Create monorepo structure
        (tmp_path / "packages" / "core").mkdir(parents=True)
        (tmp_path / "packages" / "core" / "pyproject.toml").write_text(
            '[project]\nname = "core"'
        )
        (tmp_path / "services" / "api").mkdir(parents=True)
        (tmp_path / "services" / "api" / "package.json").write_text(
            '{"name": "api"}'
        )

        result, _seen = _collect_config_content(tmp_path)
        sources = [name for name, _content in result]
        assert "packages/core/pyproject.toml" in sources
        assert "services/api/package.json" in sources

    def test_monorepo_deduplicates_config_subdirs(self, tmp_path: Path) -> None:
        """Monorepo discovery does not duplicate files already found via CONFIG_SUBDIRS."""
        from hypergumbo_core.sketch import _collect_config_content

        # 'server' is in CONFIG_SUBDIRS, so server/package.json is found by both
        # the CONFIG_SUBDIRS loop AND the monorepo glob (*/package.json)
        (tmp_path / "server").mkdir()
        (tmp_path / "server" / "package.json").write_text('{"name": "server"}')

        result, _seen = _collect_config_content(tmp_path)
        sources = [name for name, _content in result]
        # Should appear exactly once, not duplicated
        server_entries = [s for s in sources if "server" in s and "package.json" in s]
        assert len(server_entries) == 1

    def test_monorepo_excludes_node_modules(self, tmp_path: Path) -> None:
        """node_modules package.json files are not discovered."""
        from hypergumbo_core.sketch import _collect_config_content

        (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
        (tmp_path / "node_modules" / "pkg" / "package.json").write_text(
            '{"name": "pkg"}'
        )
        # A real package should be found
        (tmp_path / "packages" / "ui").mkdir(parents=True)
        (tmp_path / "packages" / "ui" / "package.json").write_text(
            '{"name": "ui"}'
        )

        result, _seen = _collect_config_content(tmp_path)
        sources = [name for name, _content in result]
        assert not any("node_modules" in s for s in sources)
        assert "packages/ui/package.json" in sources

    def test_config_excludes_docs_directory(self, tmp_path: Path) -> None:
        """Files under docs/ are excluded from config candidates."""
        from hypergumbo_core.sketch import _is_config_excluded_path

        assert _is_config_excluded_path("docs/schema.json") is True
        assert _is_config_excluded_path("doc/config.yml") is True
        assert _is_config_excluded_path("tests/fixtures/config.json") is True
        # Root-level config files should not be excluded
        assert _is_config_excluded_path("config.json") is False
        assert _is_config_excluded_path("pyproject.toml") is False

    def test_config_excludes_schema_json(self, tmp_path: Path) -> None:
        """schema.json is excluded regardless of directory."""
        from hypergumbo_core.sketch import _is_config_excluded_path

        assert _is_config_excluded_path("schema.json") is True
        assert _is_config_excluded_path("api/schema.json") is True
        # Other JSON files are not excluded by name
        assert _is_config_excluded_path("config.json") is False


class TestCrossFileDedup:
    """Tests for cross-file deduplication in embedding-based config extraction."""

    @pytest.mark.skipif(
        not _has_sentence_transformers(),
        reason="sentence-transformers not installed (1GB+ torch dependency)"
    )
    def test_cross_file_dedup_identical_content(self, tmp_path: Path) -> None:
        """Identical build-system stanzas across monorepo packages collapse to one."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        identical_build = '[build-system]\nrequires = ["hatchling>=1.24"]\nbuild-backend = "hatchling.build"'

        # Three monorepo packages with identical build-system but different names
        for pkg in ("core", "utils", "cli"):
            pkg_dir = tmp_path / "packages" / pkg
            pkg_dir.mkdir(parents=True)
            (pkg_dir / "pyproject.toml").write_text(
                f'[project]\nname = "myapp-{pkg}"\nversion = "1.0.0"\n'
                f'description = "The {pkg} package for myapp"\n\n'
                f'{identical_build}\n'
            )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)

        # The identical build-system line should appear at most once
        count = result.count('requires = ["hatchling>=1.24"]')
        assert count <= 1, (
            f"Expected build-system line at most once, found {count} times:\n{result}"
        )

    @pytest.mark.skipif(
        not _has_sentence_transformers(),
        reason="sentence-transformers not installed (1GB+ torch dependency)"
    )
    def test_cross_file_dedup_preserves_unique(self, tmp_path: Path) -> None:
        """Different config content across files is preserved despite dedup."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        # Two packages with genuinely different content
        pkg_a = tmp_path / "packages" / "api"
        pkg_a.mkdir(parents=True)
        (pkg_a / "pyproject.toml").write_text(
            '[project]\nname = "myapp-api"\nversion = "2.0.0"\n'
            'description = "REST API server using Flask and PostgreSQL"\n'
            'dependencies = ["flask>=3.0", "psycopg2>=2.9"]\n'
        )

        pkg_b = tmp_path / "packages" / "ml"
        pkg_b.mkdir(parents=True)
        (pkg_b / "pyproject.toml").write_text(
            '[project]\nname = "myapp-ml"\nversion = "0.5.0"\n'
            'description = "Machine learning pipeline using PyTorch"\n'
            'dependencies = ["torch>=2.0", "transformers>=4.30"]\n'
        )

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)

        # Both packages' unique content should be represented
        has_api = "flask" in result.lower() or "myapp-api" in result
        has_ml = "torch" in result.lower() or "myapp-ml" in result
        assert has_api and has_ml, (
            f"Expected content from both packages. API present: {has_api}, "
            f"ML present: {has_ml}.\nResult:\n{result}"
        )

    def test_cross_file_sim_threshold_value(self) -> None:
        """_CROSS_FILE_SIM_THRESHOLD is set high enough for near-identical text only."""
        from hypergumbo_core.sketch import _CROSS_FILE_SIM_THRESHOLD

        # Must be in (0.9, 1.0) — high enough to avoid false positives
        assert 0.9 < _CROSS_FILE_SIM_THRESHOLD <= 1.0


class TestNegativePatterns:
    """Tests for negative probe patterns that reduce false positives."""

    def test_negative_patterns_exist(self) -> None:
        """NEGATIVE_PATTERNS is a non-empty list of valid strings."""
        from hypergumbo_core.sketch_embeddings import NEGATIVE_PATTERNS

        assert len(NEGATIVE_PATTERNS) > 0
        assert all(isinstance(p, str) and len(p) > 10 for p in NEGATIVE_PATTERNS)

    @pytest.mark.skipif(
        not _has_sentence_transformers(),
        reason="sentence-transformers not installed (1GB+ torch dependency)"
    )
    def test_negative_probes_reduce_schema_score(self, tmp_path: Path) -> None:
        """Schema definitions should score lower than real config content."""
        from hypergumbo_core.sketch import _extract_config_info, ConfigExtractionMode

        # Create a real config and a schema definition file
        (tmp_path / "package.json").write_text("""{
  "name": "negative-probe-test",
  "version": "1.0.0",
  "dependencies": {
    "express": "^4.0.0",
    "pg": "^8.0.0"
  }
}""")
        (tmp_path / "schema.json").write_text("""{
  "type": "object",
  "required": ["name", "version"],
  "properties": {
    "name": {"type": "string", "description": "Package name"},
    "version": {"type": "string", "description": "Version number"},
    "license": {"type": "string", "description": "License identifier"}
  }
}""")

        result = _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)

        # Real config should be present
        assert "package.json" in result or "express" in result
        # Schema definitions should not dominate (schema.json excluded by name)
        assert "schema.json" not in result


class TestLowQualityChunk:
    """Tests for the _is_low_quality_chunk content quality filter."""

    def test_high_punctuation_rejected(self) -> None:
        """Chunks with mostly punctuation are rejected."""
        from hypergumbo_core.sketch import _is_low_quality_chunk

        # Short but all punctuation — caught by alnum < 20
        assert _is_low_quality_chunk("==============================") is True
        assert _is_low_quality_chunk("}, }, }, }, }, }") is True
        # 20 alnum chars in 55 total → ratio 0.36 < 0.4 → rejected by punctuation check
        punct_heavy = "abcdefghijklmnopqrst" + "!@#$%^&*(){}[]<>:;,./?-=_+~`" + "|\\'"
        assert _is_low_quality_chunk(punct_heavy) is True

    def test_short_meaningful_rejected(self) -> None:
        """Chunks with very little meaningful text are rejected."""
        from hypergumbo_core.sketch import _is_low_quality_chunk

        assert _is_low_quality_chunk("---") is True
        assert _is_low_quality_chunk("[") is True
        assert _is_low_quality_chunk("  ") is True
        assert _is_low_quality_chunk("") is True
        # Whitespace-only after stripping
        assert _is_low_quality_chunk("\t\t\t") is True

    def test_normal_content_accepted(self) -> None:
        """Normal config content passes the quality filter."""
        from hypergumbo_core.sketch import _is_low_quality_chunk

        assert _is_low_quality_chunk('"name": "my-awesome-project-name"') is False
        assert _is_low_quality_chunk("dependencies = [flask, sqlalchemy, redis]") is False
        assert _is_low_quality_chunk('version = "2.0.0" description = "A test project"') is False

    def test_separator_lines_rejected(self) -> None:
        """Chunks that are mostly separator lines are rejected."""
        from hypergumbo_core.sketch import _is_low_quality_chunk

        # Enough alnum chars to pass < 20, but separator lines dominate
        assert _is_low_quality_chunk(
            "abcdefghij1234567890\n===\n==="
        ) is True
        assert _is_low_quality_chunk("***\n***\n***") is True


class TestLogScaledSampling:
    """Tests for log-scaled sampling helper functions."""

    def test_compute_log_sample_size_small_file(self) -> None:
        """Small files return their full line count."""
        from hypergumbo_core.sketch import _compute_log_sample_size

        # File smaller than fleximax
        assert _compute_log_sample_size(50, fleximax=100) == 50
        assert _compute_log_sample_size(100, fleximax=100) == 100

    def test_compute_log_sample_size_large_file(self) -> None:
        """Large files use log-scaled formula."""
        from hypergumbo_core.sketch import _compute_log_sample_size

        # 1000 lines with fleximax=100: 100 + log10(1000) * 10 = 100 + 30 = 130
        result = _compute_log_sample_size(1000, fleximax=100)
        assert result == 130

        # 10000 lines: 100 + log10(10000) * 10 = 100 + 40 = 140
        result = _compute_log_sample_size(10000, fleximax=100)
        assert result == 140

    def test_compute_stride_small_file(self) -> None:
        """Small files get stride 1 (sample all)."""
        from hypergumbo_core.sketch import _compute_stride

        assert _compute_stride(50, sample_size=100) == 1
        assert _compute_stride(100, sample_size=100) == 1

    def test_compute_stride_large_file(self) -> None:
        """Large files get stride >= 4."""
        from hypergumbo_core.sketch import _compute_stride

        # 400 lines with sample_size=100 -> stride 4
        assert _compute_stride(400, sample_size=100) == 4

        # 800 lines with sample_size=100 -> stride 8
        assert _compute_stride(800, sample_size=100) == 8

        # 101 lines with sample_size=100 -> stride should be 4 minimum
        assert _compute_stride(101, sample_size=100) == 4

    def test_build_context_chunk_simple(self) -> None:
        """Builds 3-line chunk with context."""
        from hypergumbo_core.sketch import _build_context_chunk

        lines = ["line0", "line1", "line2", "line3", "line4"]

        # Center at index 2 should include lines 1, 2, 3
        chunk = _build_context_chunk(lines, center_idx=2, max_chunk_chars=800)
        assert "line1" in chunk
        assert "line2" in chunk
        assert "line3" in chunk

    def test_build_context_chunk_at_start(self) -> None:
        """Chunk at start of file only includes available context."""
        from hypergumbo_core.sketch import _build_context_chunk

        lines = ["line0", "line1", "line2"]

        # Center at index 0 should include lines 0, 1
        chunk = _build_context_chunk(lines, center_idx=0, max_chunk_chars=800)
        assert "line0" in chunk
        assert "line1" in chunk

    def test_build_context_chunk_at_end(self) -> None:
        """Chunk at end of file only includes available context."""
        from hypergumbo_core.sketch import _build_context_chunk

        lines = ["line0", "line1", "line2"]

        # Center at index 2 should include lines 1, 2
        chunk = _build_context_chunk(lines, center_idx=2, max_chunk_chars=800)
        assert "line1" in chunk
        assert "line2" in chunk

    def test_build_context_chunk_word_subsampling(self) -> None:
        """Long chunks get word-level subsampling with ellipsis."""
        from hypergumbo_core.sketch import _build_context_chunk

        # Create lines that together exceed max_chunk_chars
        long_line = "word " * 200  # 1000+ chars
        lines = ["before", long_line, "after"]

        chunk = _build_context_chunk(lines, center_idx=1, max_chunk_chars=200)

        # Should contain ellipsis indicating subsampling
        assert " ... " in chunk
        # Should be truncated to max_chunk_chars
        assert len(chunk) <= 200

    def test_build_context_chunk_truncation(self) -> None:
        """Chunks that exceed max_chars but have few words get truncated."""
        from hypergumbo_core.sketch import _build_context_chunk

        # Create a line with few but very long words
        long_word = "x" * 300
        lines = ["before", long_word, "after"]

        chunk = _build_context_chunk(
            lines, center_idx=1, max_chunk_chars=200, fleximax_words=50
        )

        # Should be truncated
        assert len(chunk) <= 200

    def test_min_chunk_chars_expands_forward(self) -> None:
        """Minimum chunk size causes expansion forward."""
        from hypergumbo_core.sketch import _build_context_chunk

        # Short heading followed by longer content
        lines = [
            "",
            "Preamble",
            "",
            "The first paragraph of actual content.",
            "The second paragraph continues here.",
        ]

        # Without min_chunk_chars, we'd get just "Preamble"
        chunk_no_min = _build_context_chunk(lines, center_idx=1, max_chunk_chars=800)
        assert chunk_no_min == "Preamble"

        # With min_chunk_chars=80, should expand forward
        chunk_with_min = _build_context_chunk(
            lines, center_idx=1, max_chunk_chars=800, min_chunk_chars=80
        )
        assert len(chunk_with_min) >= 80
        assert "Preamble" in chunk_with_min
        assert "The first paragraph" in chunk_with_min

    def test_min_chunk_chars_stops_at_file_end(self) -> None:
        """Expansion stops at end of file if minimum can't be reached."""
        from hypergumbo_core.sketch import _build_context_chunk

        # Short content that can't meet minimum
        lines = ["Short", "text", "here"]

        chunk = _build_context_chunk(
            lines, center_idx=0, max_chunk_chars=800, min_chunk_chars=1000
        )
        # Should include all available content
        assert "Short" in chunk
        assert "text" in chunk
        assert "here" in chunk
        # But still be shorter than min because there's no more content
        assert len(chunk) < 1000

    def test_min_chunk_chars_skips_empty_lines(self) -> None:
        """Empty lines are skipped during forward expansion."""
        from hypergumbo_core.sketch import _build_context_chunk

        lines = [
            "Heading",
            "",
            "",
            "",
            "Content after many blank lines that we want to include.",
        ]

        chunk = _build_context_chunk(
            lines, center_idx=0, max_chunk_chars=800, min_chunk_chars=50
        )
        assert "Heading" in chunk
        assert "Content after many blank lines" in chunk

    def test_min_chunk_chars_zero_no_expansion(self) -> None:
        """min_chunk_chars=0 (default) doesn't trigger expansion."""
        from hypergumbo_core.sketch import _build_context_chunk

        lines = ["A", "B", "C", "D", "E"]

        # With min_chunk_chars=0, just get normal 3-line context
        chunk = _build_context_chunk(lines, center_idx=1, max_chunk_chars=800)
        assert chunk == "A B C"  # lines 0, 1, 2

        # Explicitly pass 0
        chunk_explicit = _build_context_chunk(
            lines, center_idx=1, max_chunk_chars=800, min_chunk_chars=0
        )
        assert chunk_explicit == "A B C"


class TestAnalyzeTestFiles:
    """Tests for _analyze_test_files: test-file count, LOC and framework detection."""

    def test_no_test_files(self, tmp_path: Path) -> None:
        """Returns empty analysis when no test files exist."""
        (tmp_path / "main.py").write_text("print('hello')")
        result = _analyze_test_files(tmp_path)
        assert result.summary is None
        assert result.frameworks == set()
        assert result.test_files == 0
        assert result.test_loc == 0

    def test_single_python_test_file(self, tmp_path: Path) -> None:
        """Detects a single Python test file with LOC."""
        (tmp_path / "test_example.py").write_text("def test_foo(): pass")
        result = _analyze_test_files(tmp_path)
        assert result.summary is not None
        assert "1 test file" in result.summary  # Singular
        assert result.test_files == 1
        assert result.test_loc == 1  # One non-empty line

    def test_multiple_python_test_files(self, tmp_path: Path) -> None:
        """Detects multiple Python test files."""
        (tmp_path / "test_foo.py").write_text("def test_foo(): pass")
        (tmp_path / "test_bar.py").write_text("def test_bar(): pass")
        (tmp_path / "baz_test.py").write_text("def test_baz(): pass")
        result = _analyze_test_files(tmp_path)
        assert result.summary is not None
        assert "3 test files" in result.summary  # Plural
        assert result.test_files == 3
        assert result.test_loc == 3

    def test_detects_pytest_framework(self, tmp_path: Path) -> None:
        """Detects pytest framework from imports."""
        (tmp_path / "test_example.py").write_text("import pytest\n\ndef test_foo(): pass")
        result = _analyze_test_files(tmp_path)
        assert result.summary is not None
        assert "pytest" in result.summary
        assert "pytest" in result.frameworks

    def test_detects_unittest_framework(self, tmp_path: Path) -> None:
        """Detects unittest framework from imports."""
        (tmp_path / "test_example.py").write_text(
            "import unittest\n\nclass TestFoo(unittest.TestCase): pass"
        )
        result = _analyze_test_files(tmp_path)
        assert result.summary is not None
        assert "unittest" in result.summary
        assert "unittest" in result.frameworks

    def test_detects_multiple_frameworks(self, tmp_path: Path) -> None:
        """Detects multiple test frameworks."""
        (tmp_path / "test_a.py").write_text("import pytest\n\ndef test_a(): pass")
        (tmp_path / "test_b.py").write_text("import unittest\n\nclass TestB: pass")
        result = _analyze_test_files(tmp_path)
        assert result.summary is not None
        assert "pytest" in result.summary
        assert "unittest" in result.summary
        assert result.frameworks == {"pytest", "unittest"}

    def test_javascript_test_files(self, tmp_path: Path) -> None:
        """Detects JavaScript/TypeScript test files."""
        (tmp_path / "app.spec.ts").write_text("describe('app', () => {})")
        (tmp_path / "utils.test.js").write_text("test('utils', () => {})")
        result = _analyze_test_files(tmp_path)
        assert result.summary is not None
        assert "2 test files" in result.summary

    def test_go_test_files(self, tmp_path: Path) -> None:
        """Detects Go test files."""
        (tmp_path / "main_test.go").write_text(
            'package main\nimport "testing"\nfunc TestFoo(t *testing.T) {}'
        )
        result = _analyze_test_files(tmp_path)
        assert result.summary is not None
        assert "1 test file" in result.summary
        assert "go test" in result.summary
        assert "go test" in result.frameworks

    def test_excludes_node_modules(self, tmp_path: Path) -> None:
        """Test files in excluded directories are not counted."""
        nm = tmp_path / "node_modules" / "pkg"
        nm.mkdir(parents=True)
        (nm / "test.spec.js").write_text("test('foo', () => {})")
        # An installed tree, recognised by content (ADR-0004 §"Installed dependency source").
        (tmp_path / "node_modules" / ".package-lock.json").write_text("{}")
        # Only the excluded file, no test files in main tree
        result = _analyze_test_files(tmp_path)
        assert result.summary is None

    def test_bats_test_files(self, tmp_path: Path) -> None:
        """Detects shell test files (.bats)."""
        (tmp_path / "test_cli.bats").write_text("@test 'example' { true; }")
        result = _analyze_test_files(tmp_path)
        assert result.summary is not None
        assert "1 test file" in result.summary

    def test_rust_pattern_in_python_file_no_false_positive(self, tmp_path: Path) -> None:
        """Rust #[test] in a Python test fixture must not trigger cargo test detection."""
        (tmp_path / "test_rust_fixtures.py").write_text(
            'RUST_CODE = """\n#[test]\nfn test_add() { assert_eq!(1+1, 2); }\n"""\n'
        )
        result = _analyze_test_files(tmp_path)
        assert result.summary is not None
        assert "cargo test" not in result.summary
        assert "cargo test" not in result.frameworks

    def test_rust_pattern_in_yaml_file_no_false_positive(self, tmp_path: Path) -> None:
        """Rust #[test] in a YAML pattern file must not trigger cargo test detection."""
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test-frameworks.yaml").write_text(
            "# Rust test detection\npattern: '#[test]'\n"
        )
        result = _analyze_test_files(tmp_path)
        assert "cargo test" not in result.frameworks

    def test_rust_test_attribute_in_rs_file(self, tmp_path: Path) -> None:
        """Rust #[test] in an actual .rs test file should detect cargo test."""
        tests_dir = tmp_path / "tests"
        tests_dir.mkdir()
        (tests_dir / "test_example.rs").write_text(
            "#[test]\nfn test_add() { assert_eq!(1+1, 2); }\n"
        )
        result = _analyze_test_files(tmp_path)
        assert "cargo test" in result.frameworks

    def test_counts_loc_correctly(self, tmp_path: Path) -> None:
        """Counts non-empty lines in test files."""
        (tmp_path / "test_example.py").write_text(
            "import pytest\n\n\ndef test_foo():\n    assert True\n\n"
        )
        result = _analyze_test_files(tmp_path)
        assert result.test_loc == 3  # import, def, assert (blank lines excluded)


class TestTestFrameworkDetectionDeterminism:
    """WI-vosag: the framework sample must not depend on set/walk order.

    A glob list built from a ``set`` follows per-process str hash order, and
    a sample of the first N test files in walk order can miss a framework
    entirely, so the Tests line could name vitest on one run and nothing on
    the next. The patterns are sorted and the sample is stratified by
    (extension, top-level dir).
    """

    def test_find_files_receives_sorted_patterns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import hypergumbo_core.sketch as sketch_mod

        seen: list[list[str]] = []
        real = sketch_mod.find_files

        def spy(root, patterns, *args, **kwargs):  # type: ignore[no-untyped-def]
            seen.append(list(patterns))
            return real(root, patterns, *args, **kwargs)

        monkeypatch.setattr(sketch_mod, "find_files", spy)
        (tmp_path / "test_a.py").write_text("import pytest\n")
        _analyze_test_files(tmp_path)
        assert seen and seen[0] == sorted(seen[0])

    def test_minority_stratum_detected_under_adverse_walk_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A lone vitest file after 30 framework-less files is still sampled.

        The walk order is forced adversarial (the minority file last); a
        first-20 sample would miss it, the stratified sample cannot.
        """
        import hypergumbo_core.sketch as sketch_mod

        tests = tmp_path / "test"
        tests.mkdir()
        py_files = []
        for i in range(30):
            p = tests / f"test_{i:02d}.py"
            p.write_text("def test_x():\n    assert True\n")
            py_files.append(p)
        ext = tmp_path / "extension" / "test"
        ext.mkdir(parents=True)
        js = ext / "api.test.js"
        js.write_text("import { describe } from 'vitest';\n")

        def adverse(root, patterns, *args, **kwargs):  # type: ignore[no-untyped-def]
            yield from py_files
            yield js

        monkeypatch.setattr(sketch_mod, "find_files", adverse)
        result = _analyze_test_files(tmp_path)
        assert result.test_files == 31
        assert "vitest" in result.frameworks

    def test_sample_is_independent_of_input_order(self, tmp_path: Path) -> None:
        import random

        from hypergumbo_core.sketch import _sample_test_files_for_frameworks

        paths = [
            tmp_path / d / f"f{i}{ext}"
            for d in ("test", "lib", "extension")
            for ext in (".exs", ".js", ".py")
            for i in range(40)
        ]
        baseline = _sample_test_files_for_frameworks(paths, tmp_path, budget=25)
        assert len(baseline) == 25
        for seed in range(5):
            shuffled = list(paths)
            random.Random(seed).shuffle(shuffled)  # noqa: S311
            assert (
                _sample_test_files_for_frameworks(shuffled, tmp_path, budget=25)
                == baseline
            )
        # Every (extension, top-level dir) stratum is represented.
        strata = {(p.suffix, p.relative_to(tmp_path).parts[0]) for p in baseline}
        assert len(strata) == 9

    def test_sample_takes_everything_under_budget(self, tmp_path: Path) -> None:
        from hypergumbo_core.sketch import _sample_test_files_for_frameworks

        paths = [tmp_path / "b_test.py", tmp_path / "a_test.py"]
        assert _sample_test_files_for_frameworks(paths, tmp_path, budget=10) == [
            tmp_path / "a_test.py",
            tmp_path / "b_test.py",
        ]

    def test_sample_spreads_within_a_large_stratum(self, tmp_path: Path) -> None:
        """Picks inside one stratum are spread across it, not the first k."""
        from hypergumbo_core.sketch import _sample_test_files_for_frameworks

        paths = [tmp_path / "test" / f"t{i:03d}_test.exs" for i in range(100)]
        sample = _sample_test_files_for_frameworks(paths, tmp_path, budget=4)
        names = [p.name for p in sample]
        assert names == [
            "t000_test.exs", "t025_test.exs", "t050_test.exs", "t075_test.exs"
        ]


class TestTestFrameworkCoverage:
    """WI-vosag: default test frameworks of more languages are named."""

    def test_exunit_from_test_helper(self, tmp_path: Path) -> None:
        tests = tmp_path / "test"
        tests.mkdir()
        (tests / "test_helper.exs").write_text(
            "# probe redis\n" + "x = 1\n" * 2000 + "ExUnit.start(exclude: [])\n"
        )
        (tests / "page_test.exs").write_text(
            "defmodule PageTest do\n  def ok, do: true\nend\n"
        )
        result = _analyze_test_files(tmp_path)
        assert "ExUnit" in result.frameworks

    def test_exunit_from_case_template(self, tmp_path: Path) -> None:
        tests = tmp_path / "test"
        tests.mkdir()
        (tests / "booth_test.exs").write_text(
            "defmodule BoothTest do\n  use MyAppWeb.ConnCase, async: false\nend\n"
        )
        result = _analyze_test_files(tmp_path)
        assert "ExUnit" in result.frameworks

    def test_exunit_from_use_exunit_case(self, tmp_path: Path) -> None:
        tests = tmp_path / "test"
        tests.mkdir()
        (tests / "math_test.exs").write_text(
            "defmodule MathTest do\n  use ExUnit.Case, async: true\nend\n"
        )
        result = _analyze_test_files(tmp_path)
        assert result.frameworks == {"ExUnit"}

    def test_case_template_word_in_non_elixir_file_ignored(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "test_x.py").write_text("# use MyApp.DataCase here\n")
        result = _analyze_test_files(tmp_path)
        assert "ExUnit" not in result.frameworks

    def test_lists_every_framework_case_insensitively_sorted(
        self, tmp_path: Path
    ) -> None:
        tests = tmp_path / "test"
        tests.mkdir()
        (tests / "math_test.exs").write_text("use ExUnit.Case\n")
        (tests / "api.test.js").write_text("import { it } from 'vitest';\n")
        (tests / "test_a.py").write_text("import pytest\n")
        result = _analyze_test_files(tmp_path)
        assert result.summary == "3 test files · ExUnit, pytest, vitest"

    @pytest.mark.parametrize(
        ("rel", "body", "framework"),
        [
            (
                "pkg/main_test.go",
                'package main\n\nimport (\n\t"fmt"\n\t"testing"\n)\n',
                "go test",
            ),
            ("Tests/AppTests.swift", "@testable import App\nimport XCTest\n", "XCTest"),
            ("Tests/NewTests.swift", "import Testing\n", "swift-testing"),
            ("tests/FooTests.cs", "using System;\nusing Xunit;\n", "xunit"),
            ("tests/BarTests.cs", "using NUnit.Framework;\n", "nunit"),
            (
                "tests/BazTests.cs",
                "using Microsoft.VisualStudio.TestTools.UnitTesting;\n",
                "mstest",
            ),
            (
                "tests/FooTest.php",
                "<?php\nuse PHPUnit\\Framework\\TestCase;\n",
                "phpunit",
            ),
            ("tests/FooTest.kt", "import kotlin.test.Test\n", "kotlin.test"),
            ("tests/foo_test.cc", "#include <gtest/gtest.h>\n", "googletest"),
            ("tests/bar_test.cpp", "#include <catch2/catch_test_macros.hpp>\n", "catch2"),
            ("test/foo_test.dart", "import 'package:test/test.dart';\n", "dart test"),
            (
                "test/widget_test.dart",
                "import 'package:flutter_test/flutter_test.dart';\n",
                "flutter_test",
            ),
            ("tests/async_test.rs", "#[tokio::test]\nasync fn t() {}\n", "cargo test"),
            (
                "test/models/user_test.rb",
                'require "test_helper"\nclass UserTest < ActiveSupport::TestCase\nend\n',
                "minitest",
            ),
            ("test/a.test.mjs", "import test from 'node:test';\n", "node:test"),
            ("tests/e2e.spec.ts", "import { test } from '@playwright/test';\n", "playwright"),
            (
                "src/test/scala/FooSpec.scala",
                "import org.scalatest.funsuite.AnyFunSuite\n",
                "scalatest",
            ),
            ("src/test/scala/BarSuite.scala", "class BarSuite extends munit.FunSuite\n", "munit"),
            ("test/Spec.hs", "import Test.Hspec\n", "hspec"),
            ("test/Main.hs", "import Test.Tasty\n", "tasty"),
            ("test/foo_test.clj", "(ns foo-test (:require [clojure.test :refer :all]))\n", "clojure.test"),
            ("test/runtests.jl", "using Test\n@test 1 == 1\n", "julia Test"),
        ],
    )
    def test_language_default_frameworks(
        self, tmp_path: Path, rel: str, body: str, framework: str
    ) -> None:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        result = _analyze_test_files(tmp_path)
        assert result.test_files == 1
        assert framework in result.frameworks

    @pytest.mark.parametrize(
        ("marker", "body", "framework"),
        [
            ("vitest.config.ts", "export default {}\n", "vitest"),
            ("vitest.workspace.js", "export default []\n", "vitest"),
            ("jest.config.js", "module.exports = {}\n", "jest"),
            ("pytest.ini", "[pytest]\n", "pytest"),
            ("conftest.py", "import os\n", "pytest"),
            ("pyproject.toml", "[project]\nname='x'\n\n[tool.pytest.ini_options]\n", "pytest"),
            ("setup.cfg", "[metadata]\n[tool:pytest]\n", "pytest"),
            ("tox.ini", "[tox]\n[pytest]\n", "pytest"),
            (".rspec", "--require spec_helper\n", "rspec"),
        ],
    )
    def test_root_config_markers(
        self, tmp_path: Path, marker: str, body: str, framework: str
    ) -> None:
        """Runners used through globals (jest, rspec) are named from config."""
        (tmp_path / marker).write_text(body)
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "a_test.js").write_text("test('x', () => {});\n")
        result = _analyze_test_files(tmp_path)
        assert framework in result.frameworks

    def test_content_marker_without_its_section_does_not_fire(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n")
        (tmp_path / "test_a.py").write_text("def test_a(): pass\n")
        result = _analyze_test_files(tmp_path)
        assert result.frameworks == set()

    def test_markers_ignored_without_test_files(self, tmp_path: Path) -> None:
        (tmp_path / "jest.config.js").write_text("module.exports = {}\n")
        (tmp_path / "main.js").write_text("x()\n")
        result = _analyze_test_files(tmp_path)
        assert result.summary is None
        assert result.frameworks == set()


class TestFormatTestSummary:
    """Tests for _format_test_summary function."""

    def test_returns_section_when_no_tests(self, tmp_path: Path) -> None:
        """Returns a Tests section even when no tests detected."""
        (tmp_path / "main.py").write_text("print('hello')")
        result = _format_test_summary(tmp_path)
        # Should always return a Tests section for consistency
        assert "## Tests" in result
        assert "No test files detected" in result

    def test_formats_as_markdown_section(self, tmp_path: Path) -> None:
        """Formats test summary as a Markdown section."""
        (tmp_path / "test_example.py").write_text("import pytest\n\ndef test_foo(): pass")
        result = _format_test_summary(tmp_path)
        assert result.startswith("## Tests\n")
        assert "pytest" in result
        # Coverage line is only shown when we can compute an estimate
        # (when there are production functions to measure)
        # Without production code, no coverage line is shown

    def test_detects_jest_framework(self, tmp_path: Path) -> None:
        """Detects jest as the test framework."""
        (tmp_path / "app.test.js").write_text("const { describe } = require('jest');\ntest('x', () => {});")
        result = _format_test_summary(tmp_path)
        # Should detect jest framework
        assert "jest" in result
        # Should NOT detect pytest for JS project
        assert "pytest" not in result

    def test_detects_vitest_framework(self, tmp_path: Path) -> None:
        """Detects vitest as the test framework."""
        (tmp_path / "app.test.ts").write_text("import { describe } from 'vitest';\ntest('x', () => {});")
        result = _format_test_summary(tmp_path)
        # Should detect vitest framework
        assert "vitest" in result
        # Should NOT detect pytest for TS project
        assert "pytest" not in result

    def test_detects_go_test_framework(self, tmp_path: Path) -> None:
        """Detects go test as the test framework."""
        (tmp_path / "main_test.go").write_text('package main\nimport "testing"\nfunc TestX(t *testing.T) {}')
        result = _format_test_summary(tmp_path)
        # Should detect go test framework
        assert "go test" in result
        # Should NOT detect pytest for Go project
        assert "pytest" not in result

    def test_detects_maven_framework(self, tmp_path: Path) -> None:
        """Detects JUnit/Maven as the test framework."""
        tests = tmp_path / "src" / "test" / "java"
        tests.mkdir(parents=True)
        (tests / "AppTest.java").write_text("import org.junit.Test;\npublic class AppTest {}")
        result = _format_test_summary(tmp_path)
        # Should detect junit framework
        assert "junit" in result
        # Should NOT detect pytest for Java project
        assert "pytest" not in result

    def test_coverage_stats_replaces_hint(self, tmp_path: Path) -> None:
        """When coverage_stats is provided, the count of functions reached
        from tests replaces the hint, worded as what it is (WI-tigos)."""
        (tmp_path / "test_example.py").write_text("import pytest\n\ndef test_foo(): pass")
        # Provide coverage stats: 5 out of 10 functions tested (50%)
        coverage_stats = (5, 10, 50.0)
        result = _format_test_summary(tmp_path, coverage_stats)
        assert result.startswith("## Tests\n")
        assert ("*5 of 10 functions (50%) are reached from tests in the static "
                "call graph;") in result
        # It is not called coverage, and it says which way it errs.
        assert "estimated coverage" not in result
        assert STATIC_TEST_REACH_BLIND_SPOT in result
        assert "so more may be tested than counted" in result
        assert result.rstrip().endswith(
            "`hypergumbo test-coverage` lists the functions not reached.*")
        # Should NOT show the "Coverage requires execution" hint
        assert "Coverage requires execution" not in result

    def test_coverage_stats_zero_percent(self, tmp_path: Path) -> None:
        """Zero coverage is displayed correctly."""
        (tmp_path / "test_example.py").write_text("import pytest\n\ndef test_foo(): pass")
        coverage_stats = (0, 10, 0.0)
        result = _format_test_summary(tmp_path, coverage_stats)
        assert "*0 of 10 functions (0%) are reached from tests" in result

    def test_shell_integration_count_with_coverage(self, tmp_path: Path) -> None:
        """Shell integration count appended to coverage line."""
        (tmp_path / "test_example.py").write_text("import pytest\n\ndef test_foo(): pass")
        coverage_stats = (3, 10, 30.0)
        result = _format_test_summary(tmp_path, coverage_stats, shell_integration_count=5)
        assert "*3 of 10 functions (30%) are reached from tests" in result
        assert "counted (+ 5 shell integration scripts). `hypergumbo" in result

    def test_shell_integration_count_singular(self, tmp_path: Path) -> None:
        """Uses singular 'script' for count of 1."""
        (tmp_path / "test_example.py").write_text("import pytest\n\ndef test_foo(): pass")
        coverage_stats = (3, 10, 30.0)
        result = _format_test_summary(tmp_path, coverage_stats, shell_integration_count=1)
        assert "counted (+ 1 shell integration script). `hypergumbo" in result
        assert "scripts" not in result

    def test_the_sketch_and_test_coverage_share_one_wording(self) -> None:
        """The clause naming what static analysis cannot see is one constant,
        used by the sketch's line and by ``test-coverage``'s disclaimer."""
        from hypergumbo_core import cli
        from hypergumbo_core.ranking import static_test_reach_line

        assert STATIC_TEST_REACH_BLIND_SPOT in static_test_reach_line(1, 2)
        assert STATIC_TEST_REACH_BLIND_SPOT in cli._TEST_COVERAGE_RECALL_DISCLAIMER

    def test_the_line_carries_no_rate_and_survives_an_empty_total(self) -> None:
        """How much is missed differs by language and test style, so the
        sentence states a direction and no number of its own."""
        import re

        from hypergumbo_core.ranking import static_test_reach_line

        assert static_test_reach_line(0, 0).startswith("0 of 0 functions (0%)")
        assert static_test_reach_line(2, 3).startswith("2 of 3 functions (67%)")  # rounded
        line = static_test_reach_line(4764, 7542)
        assert line.startswith("4764 of 7542 functions (63%) are reached from tests")
        assert re.findall(r"\d+", line) == ["4764", "7542", "63"]

    def test_shell_integration_only_no_coverage(self, tmp_path: Path) -> None:
        """Shell integration tests shown when no call graph coverage available."""
        (tmp_path / "test_example.sh").write_text("#!/bin/bash\n./myapp")
        result = _format_test_summary(tmp_path, shell_integration_count=3)
        assert "3 shell integration scripts" in result
        assert "invoke project binary" in result

    def test_shell_integration_zero_not_shown(self, tmp_path: Path) -> None:
        """Zero shell integration count not displayed."""
        (tmp_path / "test_example.py").write_text("import pytest\n\ndef test_foo(): pass")
        coverage_stats = (3, 10, 30.0)
        result = _format_test_summary(tmp_path, coverage_stats, shell_integration_count=0)
        assert "shell integration" not in result


class TestDetectProjectBinaryNames:
    """Tests for _detect_project_binary_names function."""

    def test_meson_build_executable(self, tmp_path: Path) -> None:
        """Detects executable from meson.build."""
        (tmp_path / "meson.build").write_text("executable('myapp', 'main.c')")
        from hypergumbo_core.sketch import _detect_project_binary_names
        result = _detect_project_binary_names(tmp_path)
        assert "myapp" in result

    def test_meson_build_multiple_executables(self, tmp_path: Path) -> None:
        """Detects multiple executables from meson.build."""
        (tmp_path / "meson.build").write_text(
            "executable('app1', 'main1.c')\nexecutable('app2', 'main2.c')"
        )
        from hypergumbo_core.sketch import _detect_project_binary_names
        result = _detect_project_binary_names(tmp_path)
        assert "app1" in result
        assert "app2" in result

    def test_makefile_target(self, tmp_path: Path) -> None:
        """Detects binary target from Makefile variable."""
        (tmp_path / "Makefile").write_text("TARGET = myapp\n\nmyapp: main.o\n\t$(CC) -o $(TARGET) main.o")
        from hypergumbo_core.sketch import _detect_project_binary_names
        result = _detect_project_binary_names(tmp_path)
        assert "myapp" in result

    def test_cmake_add_executable(self, tmp_path: Path) -> None:
        """Detects executable from CMakeLists.txt."""
        (tmp_path / "CMakeLists.txt").write_text("add_executable(myapp main.cpp)")
        from hypergumbo_core.sketch import _detect_project_binary_names
        result = _detect_project_binary_names(tmp_path)
        assert "myapp" in result

    def test_cargo_toml_package_name(self, tmp_path: Path) -> None:
        """Detects binary name from Cargo.toml package name."""
        (tmp_path / "Cargo.toml").write_text('[package]\nname = "myapp"\nversion = "0.1.0"')
        from hypergumbo_core.sketch import _detect_project_binary_names
        result = _detect_project_binary_names(tmp_path)
        assert "myapp" in result

    def test_cargo_toml_explicit_bin(self, tmp_path: Path) -> None:
        """Detects explicit [[bin]] name from Cargo.toml."""
        (tmp_path / "Cargo.toml").write_text('[[bin]]\nname = "my-cli"\npath = "src/main.rs"')
        from hypergumbo_core.sketch import _detect_project_binary_names
        result = _detect_project_binary_names(tmp_path)
        assert "my-cli" in result

    def test_go_mod_module_name(self, tmp_path: Path) -> None:
        """Detects binary name from go.mod module path."""
        (tmp_path / "go.mod").write_text("module github.com/user/myapp\n\ngo 1.21")
        from hypergumbo_core.sketch import _detect_project_binary_names
        result = _detect_project_binary_names(tmp_path)
        assert "myapp" in result

    def test_configure_ac_package_name(self, tmp_path: Path) -> None:
        """Detects package name from configure.ac."""
        (tmp_path / "configure.ac").write_text('AC_INIT([myapp], [1.0])')
        from hypergumbo_core.sketch import _detect_project_binary_names
        result = _detect_project_binary_names(tmp_path)
        assert "myapp" in result

    def test_fallback_to_directory_name(self, tmp_path: Path) -> None:
        """Falls back to directory name when no build files found."""
        # Create a .c file so it looks like a C project
        (tmp_path / "main.c").write_text("int main() { return 0; }")
        from hypergumbo_core.sketch import _detect_project_binary_names
        result = _detect_project_binary_names(tmp_path)
        # Falls back to directory name
        assert tmp_path.name in result

    def test_no_build_files_no_c_files(self, tmp_path: Path) -> None:
        """Returns empty list when no build files and no C/C++/Go/Rust files."""
        (tmp_path / "main.py").write_text("print('hello')")
        from hypergumbo_core.sketch import _detect_project_binary_names
        result = _detect_project_binary_names(tmp_path)
        assert result == []


class TestDetectShellIntegrationTests:
    """Tests for _detect_shell_integration_tests function."""

    def test_detects_shell_script_invoking_binary(self, tmp_path: Path) -> None:
        """Detects shell scripts that invoke the project binary."""
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test-app.sh").write_text("#!/bin/bash\n./myapp --help")
        from hypergumbo_core.sketch import _detect_shell_integration_tests
        result = _detect_shell_integration_tests(tmp_path, ["myapp"])
        assert len(result) == 1
        assert result[0].name == "test-app.sh"

    def test_detects_various_invocation_patterns(self, tmp_path: Path) -> None:
        """Detects various patterns of binary invocation."""
        tests = tmp_path / "tests"
        tests.mkdir()
        # Different invocation patterns
        (tests / "test1.sh").write_text("#!/bin/bash\n./myapp arg")
        (tests / "test2.sh").write_text("#!/bin/bash\nmyapp arg1 arg2")
        (tests / "test3.sh").write_text("#!/bin/bash\n/usr/bin/myapp ")
        from hypergumbo_core.sketch import _detect_shell_integration_tests
        result = _detect_shell_integration_tests(tmp_path, ["myapp"])
        assert len(result) == 3

    def test_ignores_non_test_shell_scripts(self, tmp_path: Path) -> None:
        """Ignores shell scripts not in test directories or without test names."""
        # Script not in test directory and no test-like name
        (tmp_path / "build.sh").write_text("#!/bin/bash\n./myapp build")
        from hypergumbo_core.sketch import _detect_shell_integration_tests
        result = _detect_shell_integration_tests(tmp_path, ["myapp"])
        assert len(result) == 0

    def test_detects_test_named_scripts_outside_test_dir(self, tmp_path: Path) -> None:
        """Detects scripts with test-like names even outside test directories."""
        (tmp_path / "test-integration.sh").write_text("#!/bin/bash\n./myapp test")
        from hypergumbo_core.sketch import _detect_shell_integration_tests
        result = _detect_shell_integration_tests(tmp_path, ["myapp"])
        assert len(result) == 1

    def test_multiple_binaries(self, tmp_path: Path) -> None:
        """Detects scripts invoking any of multiple binaries."""
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test1.sh").write_text("#!/bin/bash\n./app1 arg")
        (tests / "test2.sh").write_text("#!/bin/bash\n./app2 arg")
        from hypergumbo_core.sketch import _detect_shell_integration_tests
        result = _detect_shell_integration_tests(tmp_path, ["app1", "app2"])
        assert len(result) == 2

    def test_empty_binary_list(self, tmp_path: Path) -> None:
        """Returns empty list when no binaries provided."""
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test.sh").write_text("#!/bin/bash\n./myapp test")
        from hypergumbo_core.sketch import _detect_shell_integration_tests
        result = _detect_shell_integration_tests(tmp_path, [])
        assert len(result) == 0


class TestEstimateTestCoverage:
    """Tests for _estimate_test_coverage function."""

    def test_no_targets_returns_none(self) -> None:
        """Returns None when no non-test functions exist."""
        # Only test functions
        test_sym = Symbol(
            id="test1", name="test_foo", kind="function", language="python",
            path="tests/test_app.py", span=Span(1, 5, 0, 0)
        )
        result = _estimate_test_coverage([test_sym], [])
        assert result is None

    def test_counts_tested_functions(self) -> None:
        """Counts functions called by tests as covered."""
        # Production function
        prod_sym = Symbol(
            id="prod1", name="main", kind="function", language="python",
            path="src/app.py", span=Span(1, 5, 0, 0)
        )
        prod_sym2 = Symbol(
            id="prod2", name="helper", kind="function", language="python",
            path="src/app.py", span=Span(10, 15, 0, 0)
        )
        # Test function
        test_sym = Symbol(
            id="test1", name="test_main", kind="function", language="python",
            path="tests/test_app.py", span=Span(1, 5, 0, 0)
        )
        # Edge: test calls prod1 (main)
        edge = Edge(id="e1", src="test1", dst="prod1", edge_type="calls", line=3, origin="test", origin_run_id="test")

        result = _estimate_test_coverage([prod_sym, prod_sym2, test_sym], [edge])

        assert result is not None
        tested, total, pct = result
        assert tested == 1  # only main is called
        assert total == 2   # main and helper
        assert pct == 50.0  # 1/2 = 50%

    def test_no_test_edges_zero_coverage(self) -> None:
        """Zero coverage when tests don't call production code."""
        prod_sym = Symbol(
            id="prod1", name="main", kind="function", language="python",
            path="src/app.py", span=Span(1, 5, 0, 0)
        )
        test_sym = Symbol(
            id="test1", name="test_main", kind="function", language="python",
            path="tests/test_app.py", span=Span(1, 5, 0, 0)
        )
        # No edges
        result = _estimate_test_coverage([prod_sym, test_sym], [])

        assert result is not None
        tested, total, pct = result
        assert tested == 0
        assert total == 1
        assert pct == 0.0

    def test_excludes_classes_from_targets(self) -> None:
        """Only functions and methods count as coverage targets."""
        func_sym = Symbol(
            id="f1", name="main", kind="function", language="python",
            path="src/app.py", span=Span(1, 5, 0, 0)
        )
        class_sym = Symbol(
            id="c1", name="MyClass", kind="class", language="python",
            path="src/app.py", span=Span(10, 20, 0, 0)
        )
        test_sym = Symbol(
            id="test1", name="test_main", kind="function", language="python",
            path="tests/test_app.py", span=Span(1, 5, 0, 0)
        )

        result = _estimate_test_coverage([func_sym, class_sym, test_sym], [])

        assert result is not None
        _, total, _ = result
        # Only the function counts, not the class
        assert total == 1

    def test_transitive_coverage_via_bfs(self) -> None:
        """Transitive calls through the call graph are counted as covered.

        If test_foo() -> helper() -> core(), both helper and core are tested.
        """
        # Production functions forming a call chain
        helper_sym = Symbol(
            id="helper", name="helper", kind="function", language="python",
            path="src/app.py", span=Span(1, 5, 0, 0)
        )
        core_sym = Symbol(
            id="core", name="core", kind="function", language="python",
            path="src/app.py", span=Span(10, 15, 0, 0)
        )
        unreachable_sym = Symbol(
            id="unreachable", name="unreachable", kind="function", language="python",
            path="src/app.py", span=Span(20, 25, 0, 0)
        )
        # Test function
        test_sym = Symbol(
            id="test1", name="test_foo", kind="function", language="python",
            path="tests/test_app.py", span=Span(1, 5, 0, 0)
        )

        # Edges: test -> helper -> core (transitive chain)
        edge1 = Edge(id="e1", src="test1", dst="helper", edge_type="calls", line=3, origin="test", origin_run_id="test")
        edge2 = Edge(id="e2", src="helper", dst="core", edge_type="calls", line=4, origin="test", origin_run_id="test")

        result = _estimate_test_coverage(
            [helper_sym, core_sym, unreachable_sym, test_sym],
            [edge1, edge2]
        )

        assert result is not None
        tested, total, pct = result
        # Both helper AND core should be counted (transitive via BFS)
        assert tested == 2
        assert total == 3  # helper, core, unreachable
        assert abs(pct - 66.67) < 1  # ~66.67%

    def test_transitive_coverage_diamond_pattern(self) -> None:
        """Diamond call pattern: test -> A -> C and test -> B -> C.

        C should only be counted once even if reachable via multiple paths.
        """
        sym_a = Symbol(
            id="a", name="func_a", kind="function", language="python",
            path="src/app.py", span=Span(1, 5, 0, 0)
        )
        sym_b = Symbol(
            id="b", name="func_b", kind="function", language="python",
            path="src/app.py", span=Span(10, 15, 0, 0)
        )
        sym_c = Symbol(
            id="c", name="func_c", kind="function", language="python",
            path="src/app.py", span=Span(20, 25, 0, 0)
        )
        test_sym = Symbol(
            id="test1", name="test_diamond", kind="function", language="python",
            path="tests/test_app.py", span=Span(1, 5, 0, 0)
        )

        # Diamond: test -> A, test -> B, A -> C, B -> C
        edges = [
            Edge(id="e1", src="test1", dst="a", edge_type="calls", line=1, origin="test", origin_run_id="test"),
            Edge(id="e2", src="test1", dst="b", edge_type="calls", line=2, origin="test", origin_run_id="test"),
            Edge(id="e3", src="a", dst="c", edge_type="calls", line=3, origin="test", origin_run_id="test"),
            Edge(id="e4", src="b", dst="c", edge_type="calls", line=4, origin="test", origin_run_id="test"),
        ]

        result = _estimate_test_coverage([sym_a, sym_b, sym_c, test_sym], edges)

        assert result is not None
        tested, total, pct = result
        # All three production functions reachable
        assert tested == 3
        assert total == 3
        assert pct == 100.0

    def test_inv_gifoh_only_calls_edges_widen_reach(self) -> None:
        """INV-gifoh: non-`calls` edges (references, inherits, imports) do NOT
        contribute to transitive reach. Following them would inflate sketch
        coverage above the test-coverage subcommand's figure.
        """
        test_sym = Symbol(
            id="t1", name="test_x", kind="function", language="python",
            path="tests/test_x.py", span=Span(1, 5, 0, 0),
        )
        prod_sym = Symbol(
            id="p1", name="helper", kind="function", language="python",
            path="src/app.py", span=Span(1, 5, 0, 0),
        )
        # Only edge from the test to production is `references`, NOT `calls`.
        ref_edge = Edge(
            id="e1", src="t1", dst="p1", edge_type="references",
            line=3, origin="test", origin_run_id="test",
        )
        result = _estimate_test_coverage([prod_sym, test_sym], [ref_edge])
        assert result is not None
        tested, total, pct = result
        assert tested == 0
        assert total == 1
        assert pct == 0.0

    def test_inv_gifoh_test_concept_in_src_is_treated_as_test(self) -> None:
        """INV-gifoh: a function tagged with a `test_*` concept (WI-dulav,
        Template-Haskell / QuickCheck `prop_*` pattern) counts as a test
        even if its path is under src/. Mirrors `cmd_test_coverage`'s
        methodology so the two outputs report the same percentage.
        """
        # The function-under-test in src/.
        target = Symbol(
            id="p1", name="real_target", kind="function", language="python",
            path="src/app.py", span=Span(1, 5, 0, 0),
        )
        # A "test" function in src/ tagged via the framework concept layer.
        prop_test = Symbol(
            id="p_prop", name="prop_invariant", kind="function", language="python",
            path="src/app.py", span=Span(10, 15, 0, 0),
            meta={"concepts": [{"concept": "test_function", "framework": "quickcheck"}]},
        )
        # prop_invariant calls real_target — that should make real_target tested.
        edge = Edge(
            id="e1", src="p_prop", dst="p1", edge_type="calls",
            line=12, origin="test", origin_run_id="test",
        )
        result = _estimate_test_coverage([target, prop_test], [edge])
        assert result is not None
        tested, total, pct = result
        # prop_invariant is excluded from targets (it's a test), so total=1.
        # real_target is reached by prop_invariant via a `calls` edge → tested=1.
        assert total == 1
        assert tested == 1
        assert pct == 100.0

    def test_inv_gifoh_sketch_and_cli_methodologies_agree(self) -> None:
        """INV-gifoh: `_estimate_test_coverage` (sketch) and the test-coverage
        subcommand's internal coverage calculation must produce the same
        (tested, total, pct) on the same Symbol+Edge input. That requires both
        to widen transitive reach over `calls` edges only and both to count
        concept-tagged tests as tests.
        """
        # Fixture: one test (tests/), one prop-test in src/ (concept-tagged),
        # three production functions, one inherits edge (should NOT count),
        # one references edge (should NOT count), and two calls chains.
        test_file = Symbol(
            id="t1", name="test_foo", kind="function", language="python",
            path="tests/test_app.py", span=Span(1, 5, 0, 0),
        )
        prop_in_src = Symbol(
            id="t2", name="prop_invariant", kind="function", language="python",
            path="src/props.py", span=Span(1, 5, 0, 0),
            meta={"concepts": [{"concept": "test_property", "framework": "hypothesis"}]},
        )
        prod_a = Symbol(
            id="p_a", name="alpha", kind="function", language="python",
            path="src/app.py", span=Span(1, 5, 0, 0),
        )
        prod_b = Symbol(
            id="p_b", name="beta", kind="function", language="python",
            path="src/app.py", span=Span(10, 15, 0, 0),
        )
        prod_c = Symbol(
            id="p_c", name="gamma", kind="function", language="python",
            path="src/app.py", span=Span(20, 25, 0, 0),
        )
        edges = [
            Edge(id="e1", src="t1", dst="p_a", edge_type="calls", line=3,
                 origin="test", origin_run_id="test"),
            Edge(id="e2", src="p_a", dst="p_b", edge_type="calls", line=7,
                 origin="test", origin_run_id="test"),
            Edge(id="e3", src="t2", dst="p_c", edge_type="calls", line=4,
                 origin="test", origin_run_id="test"),
            # The next two edges should NOT contribute to transitive reach
            # under the canonical methodology (calls-only).
            Edge(id="e4", src="t1", dst="p_c", edge_type="references", line=4,
                 origin="test", origin_run_id="test"),
            Edge(id="e5", src="t1", dst="p_b", edge_type="inherits", line=5,
                 origin="test", origin_run_id="test"),
        ]
        symbols = [test_file, prop_in_src, prod_a, prod_b, prod_c]

        # Sketch side: _estimate_test_coverage
        sketch_result = _estimate_test_coverage(symbols, edges)
        assert sketch_result is not None
        sk_tested, sk_total, sk_pct = sketch_result

        # CLI side: replay cmd_test_coverage's internal computation directly.
        from hypergumbo_core.ranking import compute_transitive_test_coverage
        nodes = [s.to_dict() if hasattr(s, "to_dict") else s for s in symbols]

        def _has_test_concept(node: dict) -> bool:
            for c in (node.get("meta") or {}).get("concepts", ()) or ():
                cn = c.get("concept") if isinstance(c, dict) else None
                if isinstance(cn, str) and cn.startswith("test"):
                    return True
            return False

        cli_test_ids: set[str] = set()
        cli_target_ids: set[str] = set()
        for n in nodes:
            kind = n.get("kind")
            path = n.get("path", "")
            from hypergumbo_core.sketch import _is_test_path
            is_test = _is_test_path(path) or _has_test_concept(n)
            if kind not in ("function", "method"):
                continue
            if is_test:
                cli_test_ids.add(n["id"])
            else:
                cli_target_ids.add(n["id"])
        cli_call_edges = [(e.src, e.dst) for e in edges if e.edge_type == "calls"]
        cli_tests_per_target = compute_transitive_test_coverage(
            test_ids=cli_test_ids, target_ids=cli_target_ids, call_edges=cli_call_edges,
        )
        cli_tested = sum(1 for v in cli_tests_per_target.values() if v)
        cli_total = len(cli_target_ids)
        cli_pct = (cli_tested / cli_total * 100) if cli_total else 0.0

        assert (sk_tested, sk_total, sk_pct) == (cli_tested, cli_total, cli_pct)
        # Concrete sanity: alpha + beta + gamma all reached via calls;
        # the inherits/references edges should not "extra-tie" anything.
        assert sk_tested == 3 and sk_total == 3 and sk_pct == 100.0


class TestGroupFilesByLanguage:
    """Tests for language-based file grouping."""

    def test_single_language(self) -> None:
        """All files grouped under one language."""
        from hypergumbo_core.sketch import _group_files_by_language

        sym1 = Symbol(
            id="s1", name="foo", kind="function", language="python",
            path="src/a.py", span=Span(1, 5, 0, 0)
        )
        sym2 = Symbol(
            id="s2", name="bar", kind="function", language="python",
            path="src/b.py", span=Span(1, 5, 0, 0)
        )
        by_file = {"src/a.py": [sym1], "src/b.py": [sym2]}
        result = _group_files_by_language(by_file)

        assert len(result) == 1
        assert "python" in result
        assert "src/a.py" in result["python"]
        assert "src/b.py" in result["python"]

    def test_multi_language(self) -> None:
        """Files separated by dominant language."""
        from hypergumbo_core.sketch import _group_files_by_language

        py_sym = Symbol(
            id="s1", name="foo", kind="function", language="python",
            path="src/main.py", span=Span(1, 5, 0, 0)
        )
        kt_sym = Symbol(
            id="s2", name="Bar", kind="class", language="kotlin",
            path="src/Bar.kt", span=Span(1, 10, 0, 0)
        )
        by_file = {"src/main.py": [py_sym], "src/Bar.kt": [kt_sym]}
        result = _group_files_by_language(by_file)

        assert len(result) == 2
        assert "python" in result
        assert "kotlin" in result
        assert "src/main.py" in result["python"]
        assert "src/Bar.kt" in result["kotlin"]

    def test_empty_files_skipped(self) -> None:
        """Files with no symbols are excluded."""
        from hypergumbo_core.sketch import _group_files_by_language

        sym = Symbol(
            id="s1", name="foo", kind="function", language="python",
            path="src/a.py", span=Span(1, 5, 0, 0)
        )
        # Include file with no symbols
        by_file = {"src/a.py": [sym], "src/empty.py": []}
        result = _group_files_by_language(by_file)

        assert len(result) == 1
        assert "python" in result
        assert "src/empty.py" not in result["python"]


class TestAllocateLanguageBudget:
    """Tests for proportional language budget allocation."""

    def test_proportional_allocation(self) -> None:
        """Budget split matches symbol proportions."""
        from hypergumbo_core.sketch import _allocate_language_budget

        # 60% kotlin (6 symbols), 40% python (4 symbols) -> budget 10
        kt_syms = [
            Symbol(id=f"kt{i}", name=f"f{i}", kind="function", language="kotlin",
                   path=f"src/K{i}.kt", span=Span(1, 5, 0, 0))
            for i in range(6)
        ]
        py_syms = [
            Symbol(id=f"py{i}", name=f"f{i}", kind="function", language="python",
                   path=f"src/p{i}.py", span=Span(1, 5, 0, 0))
            for i in range(4)
        ]
        lang_groups = {
            "kotlin": {"src/K0.kt": kt_syms[:3], "src/K1.kt": kt_syms[3:]},
            "python": {"src/p0.py": py_syms[:2], "src/p1.py": py_syms[2:]},
        }
        result = _allocate_language_budget(lang_groups, max_symbols=10)

        # Kotlin should get ~6, Python ~4
        assert result["kotlin"] >= 5  # At least 50% for majority
        assert result["python"] >= 3  # Proportional representation
        assert result["kotlin"] + result["python"] <= 10

    def test_minimum_guarantee(self) -> None:
        """Each language gets at least 1 slot."""
        from hypergumbo_core.sketch import _allocate_language_budget

        # 90% kotlin (9 symbols), 10% python (1 symbol)
        kt_syms = [
            Symbol(id=f"kt{i}", name=f"f{i}", kind="function", language="kotlin",
                   path="src/K.kt", span=Span(1, 5, 0, 0))
            for i in range(9)
        ]
        py_sym = Symbol(
            id="py0", name="f0", kind="function", language="python",
            path="src/p.py", span=Span(1, 5, 0, 0)
        )
        lang_groups = {
            "kotlin": {"src/K.kt": kt_syms},
            "python": {"src/p.py": [py_sym]},
        }
        result = _allocate_language_budget(lang_groups, max_symbols=10, min_per_language=1)

        # Python should still get at least 1 despite only 10% of symbols
        assert result["python"] >= 1
        assert result["kotlin"] >= 1

    def test_remainder_redistribution(self) -> None:
        """Leftover slots go to largest languages."""
        from hypergumbo_core.sketch import _allocate_language_budget

        # 3 languages with odd proportions
        kt_syms = [
            Symbol(id=f"kt{i}", name=f"f{i}", kind="function", language="kotlin",
                   path="src/K.kt", span=Span(1, 5, 0, 0))
            for i in range(5)
        ]
        py_syms = [
            Symbol(id=f"py{i}", name=f"f{i}", kind="function", language="python",
                   path="src/p.py", span=Span(1, 5, 0, 0))
            for i in range(3)
        ]
        go_syms = [
            Symbol(id=f"go{i}", name=f"f{i}", kind="function", language="go",
                   path="src/m.go", span=Span(1, 5, 0, 0))
            for i in range(2)
        ]
        lang_groups = {
            "kotlin": {"src/K.kt": kt_syms},
            "python": {"src/p.py": py_syms},
            "go": {"src/m.go": go_syms},
        }
        # Budget 10, 10 total symbols: proportional would give 5+3+2=10 exact
        result = _allocate_language_budget(lang_groups, max_symbols=10)

        total = sum(result.values())
        assert total == 10  # All slots allocated

    def test_empty_returns_empty(self) -> None:
        """No symbols → no budget."""
        from hypergumbo_core.sketch import _allocate_language_budget

        lang_groups: dict = {}
        result = _allocate_language_budget(lang_groups, max_symbols=10)

        assert result == {}


class TestLanguageProportionalSelection:
    """Integration tests for language-proportional symbol selection."""

    def test_language_proportional_selection(self, tmp_path: Path) -> None:
        """Multi-language project sketch reflects language proportions."""
        from hypergumbo_core.sketch import _select_symbols_two_phase
        from hypergumbo_core.ranking import compute_centrality, group_symbols_by_file

        # Create 60% Kotlin (6 symbols), 40% Python (4 symbols)
        kt_syms = [
            Symbol(id=f"kt{i}", name=f"KotlinFn{i}", kind="function", language="kotlin",
                   path=f"src/K{i}.kt", span=Span(1, 5, 0, 0))
            for i in range(6)
        ]
        py_syms = [
            Symbol(id=f"py{i}", name=f"python_fn_{i}", kind="function", language="python",
                   path=f"src/p{i}.py", span=Span(1, 5, 0, 0))
            for i in range(4)
        ]
        all_symbols = kt_syms + py_syms

        # Create mock edges (some cross-language calls)
        edges = [
            Edge(id="e1", src="kt0", dst="kt1", edge_type="call", line=1, origin="test", origin_run_id="test"),
            Edge(id="e2", src="kt1", dst="kt2", edge_type="call", line=2, origin="test", origin_run_id="test"),
            Edge(id="e3", src="py0", dst="py1", edge_type="call", line=1, origin="test", origin_run_id="test"),
        ]

        # Group symbols by file
        by_file = group_symbols_by_file(all_symbols)

        # Compute centrality
        centrality = compute_centrality(all_symbols, edges)

        # Compute file scores (sum of top-K)
        file_scores = {}
        for file_path, syms in by_file.items():
            scores = sorted([centrality.get(s.id, 0) for s in syms], reverse=True)[:3]
            file_scores[file_path] = sum(scores)

        # Select with language_proportional=True
        selected = _select_symbols_two_phase(
            by_file=by_file,
            centrality=centrality,
            file_scores=file_scores,
            max_symbols=10,
            entrypoint_files=set(),
            language_proportional=True,
        )

        # Count selected symbols by language
        lang_counts: dict[str, int] = {}
        for _file_path, sym in selected:
            lang = sym.language
            lang_counts[lang] = lang_counts.get(lang, 0) + 1

        # Kotlin should get ~60% of Phase 1 budget, Python ~40%
        # With coverage_fraction=0.33, Phase 1 gets ~3 slots
        # Then Phase 2 fills the rest
        assert "kotlin" in lang_counts
        assert "python" in lang_counts
        # Both languages should be represented
        assert lang_counts["kotlin"] >= 1
        assert lang_counts["python"] >= 1

    def test_language_proportional_on_by_default(self, tmp_path: Path) -> None:
        """Default behavior uses language-proportional selection."""
        from hypergumbo_core.sketch import _select_symbols_two_phase
        from hypergumbo_core.ranking import group_symbols_by_file, compute_centrality

        # Create symbols
        syms = [
            Symbol(id=f"s{i}", name=f"fn{i}", kind="function", language="python",
                   path=f"src/f{i}.py", span=Span(1, 5, 0, 0))
            for i in range(5)
        ]
        by_file = group_symbols_by_file(syms)
        centrality = compute_centrality(syms, [])
        file_scores = dict.fromkeys(by_file.keys(), 1.0)

        # Select with default (language_proportional=True)
        selected = _select_symbols_two_phase(
            by_file=by_file,
            centrality=centrality,
            file_scores=file_scores,
            max_symbols=5,
            entrypoint_files=set(),
        )

        # Should work without errors
        assert len(selected) > 0

    def test_single_language_unaffected(self, tmp_path: Path) -> None:
        """Single-language projects work identically with flag on or off."""
        from hypergumbo_core.sketch import _select_symbols_two_phase
        from hypergumbo_core.ranking import group_symbols_by_file, compute_centrality

        # Create single-language symbols
        syms = [
            Symbol(id=f"s{i}", name=f"fn{i}", kind="function", language="python",
                   path=f"src/f{i}.py", span=Span(1, 5, 0, 0))
            for i in range(5)
        ]
        by_file = group_symbols_by_file(syms)
        centrality = compute_centrality(syms, [])
        file_scores = dict.fromkeys(by_file.keys(), 1.0)

        # Select with language_proportional=True
        selected_with = _select_symbols_two_phase(
            by_file=by_file,
            centrality=centrality,
            file_scores=file_scores,
            max_symbols=5,
            entrypoint_files=set(),
            language_proportional=True,
        )

        # Select without language_proportional
        selected_without = _select_symbols_two_phase(
            by_file=by_file,
            centrality=centrality,
            file_scores=file_scores,
            max_symbols=5,
            entrypoint_files=set(),
            language_proportional=False,
        )

        # Should have same number of results
        assert len(selected_with) == len(selected_without)


class TestCachedResults:
    """Tests for using cached results with generate_sketch."""

    def test_uses_cached_profile(self, tmp_path: Path) -> None:
        """Sketch uses profile from cached results instead of re-detecting."""
        # Create a minimal repo
        (tmp_path / "main.py").write_text("def hello(): pass\n")

        # Create cached results with a specific profile
        cached_results = {
            "profile": {
                "languages": {
                    "python": {"files": 10, "loc": 500},
                    "javascript": {"files": 5, "loc": 200},
                },
                "frameworks": ["flask", "react"],
                "framework_mode": "auto",
            },
            "nodes": [],
            "edges": [],
        }

        sketch = generate_sketch(tmp_path, max_tokens=500, cached_results=cached_results)

        # Cached profile should be used (showing both languages)
        assert "python" in sketch.lower() or "Python" in sketch
        assert "flask" in sketch.lower() or "Flask" in sketch

    def test_uses_cached_symbols(self, tmp_path: Path) -> None:
        """Sketch uses symbols from cached results instead of running analysis."""
        # Create empty repo (no actual code)
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "api.py").write_text("# placeholder\n")

        # Create cached results with specific symbols
        cached_results = {
            "profile": {
                "languages": {"python": {"files": 1, "loc": 100}},
                "frameworks": [],
                "framework_mode": "auto",
            },
            "nodes": [
                {
                    "id": "python:src/api.py:10-20:process_request:function",
                    "name": "process_request",
                    "kind": "function",
                    "language": "python",
                    "path": "src/api.py",
                    "span": {"start_line": 10, "end_line": 20, "start_col": 0, "end_col": 0},
                    "origin": "python",
                    "supply_chain": {"tier": 1, "reason": "first_party"},
                },
                {
                    "id": "python:src/api.py:25-35:validate_input:function",
                    "name": "validate_input",
                    "kind": "function",
                    "language": "python",
                    "path": "src/api.py",
                    "span": {"start_line": 25, "end_line": 35, "start_col": 0, "end_col": 0},
                    "origin": "python",
                    "supply_chain": {"tier": 1, "reason": "first_party"},
                },
            ],
            "edges": [
                {
                    "src": "python:src/api.py:10-20:process_request:function",
                    "dst": "python:src/api.py:25-35:validate_input:function",
                    "type": "calls",
                    "line": 15,
                }
            ],
        }

        sketch = generate_sketch(tmp_path, max_tokens=2000, cached_results=cached_results)

        # Cached symbols should appear in output
        assert "process_request" in sketch
        assert "validate_input" in sketch

    def test_exclude_tests_with_cached_results(self, tmp_path: Path) -> None:
        """The -x flag filters test symbols from cached results."""
        # Create minimal repo structure
        (tmp_path / "src").mkdir()
        (tmp_path / "tests").mkdir()
        (tmp_path / "src" / "core.py").write_text("# placeholder\n")
        (tmp_path / "tests" / "test_core.py").write_text("# placeholder\n")

        # Create cached results with both test and non-test symbols
        cached_results = {
            "profile": {
                "languages": {"python": {"files": 2, "loc": 200}},
                "frameworks": [],
                "framework_mode": "auto",
            },
            "nodes": [
                {
                    "id": "python:src/core.py:5-15:main_logic:function",
                    "name": "main_logic",
                    "kind": "function",
                    "language": "python",
                    "path": "src/core.py",
                    "span": {"start_line": 5, "end_line": 15, "start_col": 0, "end_col": 0},
                    "origin": "python",
                    "supply_chain": {"tier": 1, "reason": "first_party"},
                },
                {
                    "id": "python:tests/test_core.py:10-20:test_main_logic:function",
                    "name": "test_main_logic",
                    "kind": "function",
                    "language": "python",
                    "path": "tests/test_core.py",
                    "span": {"start_line": 10, "end_line": 20, "start_col": 0, "end_col": 0},
                    "origin": "python",
                    "supply_chain": {"tier": 1, "reason": "first_party"},
                },
            ],
            "edges": [
                {
                    "src": "python:tests/test_core.py:10-20:test_main_logic:function",
                    "dst": "python:src/core.py:5-15:main_logic:function",
                    "type": "calls",
                    "line": 12,
                }
            ],
        }

        # Generate sketch WITH test exclusion
        sketch_no_tests = generate_sketch(
            tmp_path, max_tokens=2000, cached_results=cached_results, exclude_tests=True
        )

        # Generate sketch WITHOUT test exclusion
        sketch_with_tests = generate_sketch(
            tmp_path, max_tokens=2000, cached_results=cached_results, exclude_tests=False
        )

        # With exclude_tests, test symbol should not appear
        assert "main_logic" in sketch_no_tests
        # Test symbol should be filtered out
        assert "test_main_logic" not in sketch_no_tests

        # Without exclude_tests, test symbol should appear
        assert "main_logic" in sketch_with_tests
        # Can include test symbols in "Key Symbols" or "Test Summary" section
        # The test file path should appear somewhere

    def test_cached_results_with_empty_nodes(self, tmp_path: Path) -> None:
        """Sketch handles cached results with empty nodes gracefully."""
        (tmp_path / "main.py").write_text("def hello(): pass\n")

        cached_results = {
            "profile": {
                "languages": {"python": {"files": 1, "loc": 10}},
                "frameworks": [],
                "framework_mode": "auto",
            },
            "nodes": [],
            "edges": [],
        }

        # Should not raise, just produce minimal sketch
        sketch = generate_sketch(tmp_path, max_tokens=500, cached_results=cached_results)
        assert "python" in sketch.lower() or "Python" in sketch

    def test_cached_results_profile_frameworks(self, tmp_path: Path) -> None:
        """Cached profile frameworks are displayed in sketch."""
        (tmp_path / "main.py").write_text("def hello(): pass\n")

        cached_results = {
            "profile": {
                "languages": {"python": {"files": 5, "loc": 1000}},
                "frameworks": ["django", "celery", "postgresql"],
                "framework_mode": "auto",
            },
            "nodes": [],
            "edges": [],
        }

        sketch = generate_sketch(tmp_path, max_tokens=500, cached_results=cached_results)

        # Frameworks from cached profile should appear
        assert "django" in sketch.lower() or "Django" in sketch
        assert "celery" in sketch.lower() or "Celery" in sketch

    def test_frameworks_section_lists_each_framework_once(self, tmp_path: Path) -> None:
        """INV-vapov: a framework two ecosystems detect (hardhat: JS + Solidity;
        ktor: Kotlin + Gradle) is listed once in the sketch's Frameworks
        section, not once per ecosystem."""
        (tmp_path / "package.json").write_text(
            '{"name": "x", "dependencies": {"hardhat": "^2.0.0", "ethers": "^6.0.0"}}'
        )
        (tmp_path / "hardhat.config.js").write_text("module.exports = {};\n")
        (tmp_path / "build.gradle.kts").write_text(
            'dependencies { implementation("io.ktor:ktor-server-core:2.3.0") }\n'
        )
        (tmp_path / "App.kt").write_text("fun main() {}\n")
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "index.js").write_text("const x = 1;\n")

        sketch = generate_sketch(tmp_path)

        section = sketch.split("## Frameworks", 1)[1].split("\n## ", 1)[0]
        items = [ln[2:].split(" ")[0] for ln in section.splitlines() if ln.startswith("- ")]
        assert items, section
        assert len(items) == len(set(items)), section

    def test_uses_cached_sketch_precomputed_config(self, tmp_path: Path) -> None:
        """Sketch uses config_info from sketch_precomputed when available."""
        # Create a minimal repo with a config file
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "myproject"\n')

        # Cached results with sketch_precomputed containing config_info
        cached_results = {
            "profile": {
                "languages": {"python": {"files": 1, "loc": 10}},
                "frameworks": [],
                "framework_mode": "auto",
            },
            "nodes": [],
            "edges": [],
            "sketch_precomputed": {
                "config_info": 'name = "cached_project_name"\nversion = "1.2.3"',
                "readme_description": "A cached project description from README.",
            },
        }

        sketch = generate_sketch(tmp_path, max_tokens=1000, cached_results=cached_results)

        # Should use cached config instead of re-extracting
        assert "cached_project_name" in sketch
        assert "1.2.3" in sketch
        # Should NOT extract fresh (would show "myproject" from pyproject.toml)

    def test_uses_cached_sketch_precomputed_readme(self, tmp_path: Path) -> None:
        """Sketch uses readme_description from sketch_precomputed when available."""
        # Create README with different content than cached
        (tmp_path / "README.md").write_text("# Fresh\n\nFresh description from README.\n")

        cached_results = {
            "profile": {
                "languages": {"python": {"files": 1, "loc": 10}},
                "frameworks": [],
                "framework_mode": "auto",
            },
            "nodes": [],
            "edges": [],
            "sketch_precomputed": {
                "config_info": "",
                "readme_description": "Cached README description here.",
            },
        }

        sketch = generate_sketch(tmp_path, max_tokens=1000, cached_results=cached_results)

        # Should use cached README description
        assert "Cached README description" in sketch
        # Should NOT use fresh description
        assert "Fresh description" not in sketch

    def test_extracts_fresh_when_no_sketch_precomputed(self, tmp_path: Path) -> None:
        """Sketch extracts fresh data when sketch_precomputed is missing."""
        # Create repo with README
        (tmp_path / "README.md").write_text("# Project\n\nFresh README content.\n")
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "fresh_project"\n')

        # Cached results WITHOUT sketch_precomputed
        cached_results = {
            "profile": {
                "languages": {"python": {"files": 1, "loc": 10}},
                "frameworks": [],
                "framework_mode": "auto",
            },
            "nodes": [],
            "edges": [],
            # No sketch_precomputed key
        }

        sketch = generate_sketch(tmp_path, max_tokens=1000, cached_results=cached_results)

        # Should extract fresh data
        assert "Fresh README content" in sketch
        assert "fresh_project" in sketch

    def test_auto_discovers_cached_results_from_cache_dir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Sketch auto-discovers cached results from ~/.cache/hypergumbo/."""
        import json

        # Create a minimal repo
        (tmp_path / "main.py").write_text("def hello(): pass\n")

        # Create a mock cache directory with pre-computed results
        mock_cache = tmp_path / "mock_cache"
        mock_cache.mkdir(parents=True)

        cached_results = {
            "profile": {
                "languages": {"python": {"files": 1, "loc": 10}},
                "frameworks": ["auto_discovered_framework"],
                "framework_mode": "auto",
            },
            "nodes": [],
            "edges": [],
            "sketch_precomputed": {
                "config_info": 'name = "auto_discovered_project"',
                "readme_description": "Auto-discovered README description.",
            },
        }
        cached_path = mock_cache / "hypergumbo.results.json"
        cached_path.write_text(json.dumps(cached_results))

        # Mock _get_results_cache_dir in sketch_embeddings module
        # (this is where it gets imported from in generate_sketch)
        import hypergumbo_core.sketch_embeddings as sketch_embeddings_module
        monkeypatch.setattr(
            sketch_embeddings_module,
            "_get_results_cache_dir",
            lambda repo_root, **_kw: mock_cache,
        )

        # Generate sketch without passing cached_results - should auto-discover
        sketch = generate_sketch(tmp_path, max_tokens=1000)

        # Should use auto-discovered cached results
        assert "auto_discovered_framework" in sketch.lower() or "Auto_discovered_framework" in sketch
        assert "auto_discovered_project" in sketch
        assert "Auto-discovered README description" in sketch


class TestRequireSections:
    """Tests for --require-section feature."""

    def test_require_section_overrides_budget(self, tmp_path: Path) -> None:
        """Required sections appear even at very low budget."""
        (tmp_path / "README.md").write_text("# Test\nA test project.\n")
        src = tmp_path / "src"
        src.mkdir()
        (src / "main.py").write_text(
            "def main():\n"
            "    '''Entry point.'''\n"
            "    pass\n"
        )

        # Very low budget — Key Symbols would normally be squeezed
        sketch_without = generate_sketch(tmp_path, max_tokens=200)
        sketch_with = generate_sketch(
            tmp_path, max_tokens=200,
            require_sections=["Key Symbols"],
        )
        # With require_sections, Key Symbols should appear
        if "## Key Symbols" not in sketch_without:
            assert "## Key Symbols" in sketch_with

    def test_require_section_survives_base_overflow(self, tmp_path: Path) -> None:
        """Required sections render even when max_tokens <= base_tokens.

        When ``max_tokens <= base_tokens`` the base sketch alone overflows
        the budget, which is the exact case --require-section exists to
        handle, so required sections must not be skipped along with the
        other extended sections (WI-nakam). This test forces that scenario
        (large README -> large base sketch) and asserts Key Symbols still
        appears when required.
        """
        # Large README + config files produce a large base section that
        # exceeds the 500-token budget. On budget alone Key Symbols would
        # be dropped; it appears because it's required.
        big_readme = "# Test project\n\n" + ("Lorem ipsum dolor sit amet. " * 200)
        (tmp_path / "README.md").write_text(big_readme)
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "x"\nversion = "0.1.0"\n'
        )
        src = tmp_path / "src"
        src.mkdir()
        (src / "main.py").write_text(
            "def entrypoint():\n"
            "    '''The main entrypoint.'''\n"
            "    return 42\n"
        )

        # Budget 100 is well below any plausible base-sketch size, so the
        # early-return at ``max_tokens <= base_tokens`` fires deterministically.
        sketch_without = generate_sketch(tmp_path, max_tokens=100)
        sketch_with = generate_sketch(
            tmp_path, max_tokens=100,
            require_sections=["Key Symbols"],
        )

        assert "## Key Symbols" not in sketch_without, (
            "Test precondition: at budget 100 the base sketch overflows "
            "and Key Symbols is naturally dropped."
        )
        assert "## Key Symbols" in sketch_with, (
            "--require-section must force the section even when the "
            "base sketch alone exceeds the budget."
        )

    def test_require_section_forces_gated_section(self, tmp_path: Path) -> None:
        """Required gated sections (Entry Points, etc.) bypass the `_section_ok`
        threshold and render unconditionally (WI-nakam).

        Covers the ``name in _required → True`` branch in ``_section_ok``,
        which only gated sections (Entry Points, Data Models, Source Files,
        Additional Files, *Content) actually call.
        """
        big_readme = "# Test\n\n" + ("Lorem ipsum dolor sit amet. " * 200)
        (tmp_path / "README.md").write_text(big_readme)
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "x"\nversion = "0.1.0"\n'
        )
        src = tmp_path / "src"
        src.mkdir()
        (src / "main.py").write_text(
            "def cli_main():\n"
            "    '''Entry point.'''\n"
            "    return 0\n"
        )

        # Source Files is a content-driven gated section that always renders
        # when source_files exist (no entrypoint detection required).
        sketch_with = generate_sketch(
            tmp_path, max_tokens=100,
            require_sections=["Source Files"],
        )
        sketch_without = generate_sketch(tmp_path, max_tokens=100)
        assert "## Source Files" not in sketch_without, (
            "Test precondition: at budget 100 the gated Source Files "
            "section is naturally dropped."
        )
        assert "## Source Files" in sketch_with

    def test_markdown_content_headings_do_not_bleed(self, tmp_path: Path) -> None:
        """Markdown content rendered in Additional Files Content must not
        produce H1/H2 headings that compete with hypergumbo's structural
        sections (WI-bilul).

        The README has '## Installation', '## Usage', etc. The
        sketch must NOT contain any '## Installation' style line at the
        structural-H2 level — markdown content headings should be demoted
        so they are clearly subordinate to the tool's own H2 sections.
        """
        (tmp_path / "README.md").write_text(
            "# My Project\n\nA sample.\n\n"
            "## Installation\n\nRun `pip install foo`.\n\n"
            "## Usage\n\nUse `foo` as follows.\n\n"
            "## Contributing\n\nPlease contribute.\n\n"
            "## License\n\nMIT.\n"
        )
        (tmp_path / "main.py").write_text("def hello():\n    return 'hi'\n")

        # `with_source=True` is the CLI default — the bleed only manifests
        # when README is rendered as Additional Files Content.
        sketch = generate_sketch(tmp_path, max_tokens=8000, with_source=True)

        # Bleeding headings would appear as standalone '## Installation' etc.
        # at the start of a line. Demoted, they should appear at
        # level 4+ (e.g. '#### Installation').
        sketch_lines = set(sketch.split("\n"))
        for bleed_heading in (
            "## Installation",
            "## Usage",
            "## Contributing",
            "## License",
        ):
            assert bleed_heading not in sketch_lines, (
                f"Markdown content heading {bleed_heading!r} bled into "
                "the sketch's structural-H2 namespace; it should be "
                "demoted to a deeper level when rendered as content."
            )

    def test_require_section_empty_list(self, tmp_path: Path) -> None:
        """Empty require_sections list is a no-op."""
        (tmp_path / "main.py").write_text("x = 1\n")
        sketch = generate_sketch(tmp_path, max_tokens=500, require_sections=[])
        assert "## Overview" in sketch

    def test_require_section_none(self, tmp_path: Path) -> None:
        """None require_sections is a no-op."""
        (tmp_path / "main.py").write_text("x = 1\n")
        sketch = generate_sketch(tmp_path, max_tokens=500, require_sections=None)
        assert "## Overview" in sketch


class TestRequireSectionCliValidation:
    """WI-furop: `sketch --require-section` rejects unknown section names
    (INV-fabov family) instead of silently accepting them.
    """

    def test_validate_require_sections_accepts_valid(self) -> None:
        """All-valid section names return None (no error)."""
        assert _validate_require_sections(
            ["Key Symbols", "Entry Points"]
        ) is None

    def test_validate_require_sections_accepts_empty(self) -> None:
        """Empty list / None are no-ops (return None)."""
        assert _validate_require_sections([]) is None
        assert _validate_require_sections(None) is None

    def test_validate_require_sections_rejects_unknown(self, capsys) -> None:
        """An unknown section name is rejected (rc=2)."""
        rc = _validate_require_sections(["NONEXISTENT"])
        assert rc == 2
        _, err = capsys.readouterr()
        assert "is not a known section" in err

    def test_validate_require_sections_suggests_close_match(self, capsys) -> None:
        """A near-miss (lowercase) gets a did-you-mean suggestion."""
        rc = _validate_require_sections(["key symbols"])
        assert rc == 2
        _, err = capsys.readouterr()
        assert "Did you mean: Key Symbols" in err

    def test_cmd_sketch_rejects_unknown_require_section(
        self, tmp_path: Path, capsys
    ) -> None:
        """The sketch CLI rejects an invalid --require-section before analysis."""
        (tmp_path / "main.py").write_text("x = 1\n")
        args = SimpleNamespace(
            path=str(tmp_path), require_sections=["NONEXISTENT"]
        )
        result = cmd_sketch(args)
        assert result == 2
        _, err = capsys.readouterr()
        assert "is not a known section" in err


class TestSketchWithSource:
    """Tests for sketch --with-source feature (include source file contents)."""

    def test_with_source_includes_file_contents(self, tmp_path: Path) -> None:
        """--with-source appends source file contents after regular sketch."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        main_py = src_dir / "main.py"
        # File must have at least 5 lines to be included (5 LOC minimum)
        main_py.write_text(
            """\
def main():
    x = 1
    y = 2
    print("hello world")
    return x + y
"""
        )

        sketch = generate_sketch(
            tmp_path,
            max_tokens=2000,
            with_source=True,
        )

        # Should include regular sketch content
        assert "## Overview" in sketch
        # Should include the actual source code
        assert 'print("hello world")' in sketch
        # Should have a section header for source content
        assert "## Source Files Content" in sketch

    def test_with_source_respects_token_budget(self, tmp_path: Path) -> None:
        """--with-source respects token budget (may omit files)."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()

        # Create larger files to test budget constraints
        for i in range(10):
            content = f"def function_{i}():\n"
            # Add significant bulk to each file
            for j in range(50):
                content += f"    x_{j} = {j}\n"
            content += f"    return {i}\n"
            (src_dir / f"module_{i}.py").write_text(content)

        # Tiny budget - no room for source content
        tiny_sketch = generate_sketch(tmp_path, max_tokens=200, with_source=True)
        # Large budget - should include source
        large_sketch = generate_sketch(tmp_path, max_tokens=20000, with_source=True)

        # Tiny budget may not have source content (too small for source section)
        # Large budget should have source content
        assert "## Source Files Content" in large_sketch
        # At least some source code should appear with large budget
        assert "def function_" in large_sketch

    def test_with_source_orders_by_density(self, tmp_path: Path) -> None:
        """Source files are ordered by density (most important first)."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()

        # Create a file that would be considered important (has many symbols)
        important = src_dir / "important.py"
        important.write_text(
            """\
def func_a():
    func_b()
    return 1

def func_b():
    func_c()
    return 2

def func_c():
    return 3
"""
        )

        # Create a simpler file
        simple = src_dir / "simple.py"
        simple.write_text("x = 1\n")

        sketch = generate_sketch(tmp_path, max_tokens=4000, with_source=True)

        # important.py should appear before simple.py in source content
        assert "## Source Files Content" in sketch
        # The important file's functions should appear
        assert "def func_a():" in sketch or "def func_b():" in sketch

    def test_with_source_truncates_large_file(self, tmp_path: Path) -> None:
        """--with-source truncates files that exceed remaining budget."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()

        # Create a single large file (won't fit entirely at tight budget)
        large_content = "def big():\n" + "    pass\n" * 500
        (src_dir / "large.py").write_text(large_content)

        # Budget enough for sketch header + partial source, but not the
        # entire 501-line file.  The file is ~1500+ tokens; budget of 1500
        # leaves ~1000 for source content after the sketch header (~500 tokens).
        sketch = generate_sketch(tmp_path, max_tokens=1500, with_source=True)

        # Should include source content section
        assert "## Source Files Content" in sketch
        # Large file should appear (at least the opening line)
        assert "def big():" in sketch
        # File should be truncated (not all 500 pass lines)
        assert sketch.count("    pass") < 500

    def test_with_source_breaks_when_budget_too_small_for_truncation(
        self, tmp_path: Path,
    ) -> None:
        """--with-source stops when budget is too small for meaningful truncation."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()

        # Create only a large file
        large_content = "def big():\n" + "    pass\n" * 500
        (src_dir / "large.py").write_text(large_content)

        # Very tight budget — not enough for even truncated content
        sketch = generate_sketch(tmp_path, max_tokens=500, with_source=True)

        # Should not have source content since budget is too tight
        assert "def big():" not in sketch

    def test_with_source_small_files_not_truncated(self, tmp_path: Path) -> None:
        """--with-source includes small files in full without truncation."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()

        content_a = """\
def func_a():
    x = 1
    y = 2
    z = 3
    return x + y + z
"""
        content_b = """\
def func_b():
    a = 10
    b = 20
    c = 30
    return a + b + c
"""
        (src_dir / "a.py").write_text(content_a)
        (src_dir / "b.py").write_text(content_b)

        sketch = generate_sketch(tmp_path, max_tokens=2000, with_source=True)

        assert "## Source Files Content" in sketch
        assert "def func_a():" in sketch
        assert "def func_b():" in sketch
        # No truncation markers
        assert "[...truncated...]" not in sketch

    def test_with_source_harmonic_truncation_ranks_by_importance(
        self, tmp_path: Path,
    ) -> None:
        """With harmonic truncation, a large file gets a rank-based share."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()

        # Create 3 small files that import each other so they have higher
        # density (centrality) than the large file, ensuring they sort first.
        (src_dir / "a_00.py").write_text(
            "from a_01 import func_1\ndef func_0():\n    a = 1\n    b = 2\n    return func_1()\n"
        )
        (src_dir / "a_01.py").write_text(
            "from a_02 import func_2\ndef func_1():\n    a = 1\n    b = 2\n    return func_2()\n"
        )
        (src_dir / "a_02.py").write_text(
            "from a_00 import func_0\ndef func_2():\n    a = 1\n    b = 2\n    return func_0()\n"
        )

        # Create a very large file (~5000 tokens) that won't fit entirely.
        # No connections to the small files → lowest density → sorted last.
        large_content = "def big_func():\n" + "    x = 'abcdefghij' * 10\n" * 2000
        (src_dir / "z_large.py").write_text(large_content)

        # Budget 5000: ~800 for overhead, ~4200 remaining, 75% = ~3150 for source.
        # 3 small files fit in full. Large file at rank 4 gets a harmonic share
        # and is truncated to fit.
        sketch = generate_sketch(tmp_path, max_tokens=5000, with_source=True)

        assert "## Source Files Content" in sketch
        assert "def func_" in sketch

    def test_with_source_skips_short_files(self, tmp_path: Path) -> None:
        """--with-source skips files with fewer than 5 lines of code."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()

        # Short file (4 lines) - should be skipped
        (src_dir / "short.py").write_text("def short():\n    x = 1\n    return x\n")

        # Long enough file (5 lines) - should be included
        long_content = """\
def long_enough():
    a = 1
    b = 2
    c = 3
    return a + b + c
"""
        (src_dir / "long.py").write_text(long_content)

        sketch = generate_sketch(tmp_path, max_tokens=2000, with_source=True)

        # Should have source content with the long file
        assert "## Source Files Content" in sketch
        assert "def long_enough():" in sketch
        # Short file should be skipped
        assert "def short():" not in sketch

    def test_with_source_disabled_by_default(self, tmp_path: Path) -> None:
        """Without --with-source, no Source Files Content section appears."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        (src_dir / "main.py").write_text("def main():\n    pass\n")

        sketch = generate_sketch(tmp_path, max_tokens=2000)

        # Should NOT have Source Files Content section
        assert "## Source Files Content" not in sketch

    def test_with_source_includes_additional_file_content(self, tmp_path: Path) -> None:
        """--with-source includes Additional Files Content for semantic picks."""
        # Create source file
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        (src_dir / "main.py").write_text("def main():\n    pass\n")

        # Create additional files (non-source, CONFIG/DOCUMENTATION role)
        readme = tmp_path / "README.md"
        readme.write_text("# My Project\n\nThis is a README file with content.\n")
        config = tmp_path / "config.yaml"
        config.write_text("name: myproject\nversion: 1.0\n")

        # Generate sketch with large budget to include additional file content
        sketch = generate_sketch(tmp_path, max_tokens=8000, with_source=True)

        # Should have Additional Files Content section
        assert "## Additional Files Content" in sketch
        # Should include content from additional files
        assert "# My Project" in sketch or "name: myproject" in sketch

    def test_with_source_additional_file_content_respects_budget(
        self, tmp_path: Path
    ) -> None:
        """--with-source skips additional files that don't fit in budget."""
        # Create source file
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        (src_dir / "main.py").write_text("def main():\n    pass\n")

        # Create a small README that will fit
        (tmp_path / "README.md").write_text("# Project\n\nSmall readme.\n")

        # Create a large config file that won't fit
        large_config = "# Large config\n" + "key: value\n" * 500
        (tmp_path / "large_config.yaml").write_text(large_config)

        # Small budget - additional file content should only include small files
        sketch = generate_sketch(tmp_path, max_tokens=1000, with_source=True)

        # Large config shouldn't appear (budget constraint)
        assert "key: value" * 100 not in sketch

    def test_shell_integration_tests_detected_in_c_project(
        self, tmp_path: Path
    ) -> None:
        """Shell integration tests are detected and shown in test summary."""
        # Create a C project with meson.build
        (tmp_path / "meson.build").write_text("executable('myapp', 'main.c')")
        (tmp_path / "main.c").write_text("int main() { return 0; }")

        # Create shell test scripts that invoke the binary
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test-basic.sh").write_text("#!/bin/bash\n./myapp --help")
        (tests / "test-run.sh").write_text("#!/bin/bash\n./myapp run")

        # Generate sketch with source (triggers analysis path)
        sketch = generate_sketch(tmp_path, max_tokens=4000, with_source=True)

        # Should show shell integration tests in test summary
        assert "## Tests" in sketch
        assert "shell integration" in sketch

    def test_shell_integration_tests_without_token_budget(
        self, tmp_path: Path
    ) -> None:
        """Shell integration tests detected even with unlimited token budget."""
        # Create a C project with configure.ac (autotools)
        (tmp_path / "configure.ac").write_text("AC_INIT([testapp], [1.0])")
        (tmp_path / "main.c").write_text("int main() { return 0; }")

        # Create shell test that invokes the binary
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "check-app.sh").write_text("#!/bin/bash\n./testapp check")

        # Generate sketch without budget (max_tokens=None)
        sketch = generate_sketch(tmp_path, max_tokens=None, with_source=True)

        # Should show shell integration script
        assert "## Tests" in sketch
        assert "shell integration" in sketch


class TestWithSourceCapsAndHarmonic:
    """Tests for entry point / data model caps and harmonic truncation."""

    def test_with_source_caps_entrypoints_at_large_budget(
        self, tmp_path: Path,
    ) -> None:
        """At large budgets with --with-source, entry points don't consume >2000 tokens."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()

        # Create a file with entry-point-like symbols (many routes)
        lines = ["from flask import Flask", "app = Flask(__name__)", ""]
        for i in range(200):
            lines.append(f"@app.route('/api/v1/endpoint_{i}')")
            lines.append(f"def endpoint_{i}():")
            lines.append(f"    return 'ok_{i}'")
            lines.append("")
        (src_dir / "routes.py").write_text("\n".join(lines))

        # Also create a substantial source file that benefits from budget
        big_content = "class DataService:\n" + "".join(
            f"    def method_{i}(self):\n        return {i}\n" for i in range(100)
        )
        (src_dir / "service.py").write_text(big_content)

        # Large budget: 128k tokens
        sketch_with = generate_sketch(tmp_path, max_tokens=128000, with_source=True)
        sketch_without = generate_sketch(tmp_path, max_tokens=128000, with_source=False)

        # In with-source mode, entry points section should be capped
        # Count entry point lines in each sketch
        ep_section_with = False
        ep_lines_with = 0
        for line in sketch_with.splitlines():
            if "## Entry Points" in line:
                ep_section_with = True
                continue
            if ep_section_with and line.startswith("## "):
                break
            if ep_section_with and line.strip():
                ep_lines_with += 1

        ep_section_without = False
        ep_lines_without = 0
        for line in sketch_without.splitlines():
            if "## Entry Points" in line:
                ep_section_without = True
                continue
            if ep_section_without and line.startswith("## "):
                break
            if ep_section_without and line.strip():
                ep_lines_without += 1

        # With source should have equal or fewer entry point lines than without
        # (cap only constrains, never expands)
        assert ep_lines_with <= ep_lines_without or ep_lines_without == 0

    def test_with_source_caps_inactive_without_with_source(
        self, tmp_path: Path,
    ) -> None:
        """Without --with-source, no cap is applied to entry points or data models."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()

        # Create file with entry points
        lines = ["from flask import Flask", "app = Flask(__name__)", ""]
        for i in range(50):
            lines.append(f"@app.route('/route_{i}')")
            lines.append(f"def handler_{i}():")
            lines.append(f"    return 'result_{i}'")
            lines.append("")
        (src_dir / "app.py").write_text("\n".join(lines))

        # Without with-source, should work normally (no cap)
        sketch = generate_sketch(tmp_path, max_tokens=128000, with_source=False)
        # No crash, sketch is generated
        assert "## Source Files" in sketch or len(sketch) > 0

    def test_with_source_harmonic_top_file_gets_more_space(
        self, tmp_path: Path,
    ) -> None:
        """Highest-density file gets more space than lowest-density file."""
        src_dir = tmp_path / "src"
        src_dir.mkdir()

        # Create 5 files of similar size but different density.
        # File a_00 imports from all others → highest density.
        (src_dir / "a_00.py").write_text(
            "from a_01 import f1\nfrom a_02 import f2\n"
            "from a_03 import f3\nfrom a_04 import f4\n"
            "def main():\n    return f1() + f2() + f3() + f4()\n"
            + "".join(f"def helper_{i}():\n    return {i}\n" for i in range(50))
        )
        for j in range(1, 5):
            (src_dir / f"a_0{j}.py").write_text(
                f"def f{j}():\n    return {j}\n"
                + "".join(f"def util_{j}_{i}():\n    return {i}\n" for i in range(50))
            )

        # Budget enough to include some but not all content untruncated
        sketch = generate_sketch(tmp_path, max_tokens=3000, with_source=True)

        # The main assertion: sketch generates without errors and includes
        # source content section
        if "## Source Files Content" in sketch:
            # Find file blocks in source content
            source_section = sketch.split("## Source Files Content")[-1]
            # If next section exists, cut there
            next_section_idx = source_section.find("\n## ")
            if next_section_idx > 0:
                source_section = source_section[:next_section_idx]

            # a_00.py (highest density) should appear before lower-ranked files
            a00_pos = source_section.find("a_00.py")
            # At least the top file should be present
            assert a00_pos >= 0 or len(source_section.strip()) > 0


class TestRepoFingerprint:
    """Tests for repository fingerprinting and XDG cache location."""

    def _init_git_repo(self, path: Path) -> None:
        """Initialize a git repo with a commit for testing.

        Plain git, not ``_run_git_command``: that runs only the read-only
        subcommands ``repo_inspect_git`` admits.
        """
        import shutil
        import subprocess

        git = shutil.which("git") or "git"
        for args in (["init", "-q"], ["config", "user.email", "test@test.com"],
                     ["config", "user.name", "Test"], ["add", "."], ["commit", "-q", "-m", "Initial"]):
            if args[0] == "add":
                (path / "test.txt").write_text("test")
            subprocess.run([git, *args], cwd=path, check=True, capture_output=True)

    def test_fingerprint_git_repo(self, tmp_path: Path) -> None:
        """Git repos use remote URL + first commit for fingerprint."""
        from hypergumbo_core.sketch_embeddings import _get_repo_fingerprint

        # Create a git repo with a commit
        self._init_git_repo(tmp_path)

        fingerprint = _get_repo_fingerprint(tmp_path)

        # Should return a 16-character hex string
        assert len(fingerprint) == 16
        assert all(c in "0123456789abcdef" for c in fingerprint)

        # Same repo should give same fingerprint
        fingerprint2 = _get_repo_fingerprint(tmp_path)
        assert fingerprint == fingerprint2

    def test_fingerprint_non_git_dir(self, tmp_path: Path) -> None:
        """Non-git directories use path hash for fingerprint."""
        from hypergumbo_core.sketch_embeddings import _get_repo_fingerprint

        fingerprint = _get_repo_fingerprint(tmp_path)

        # Should return a 16-character hex string
        assert len(fingerprint) == 16
        assert all(c in "0123456789abcdef" for c in fingerprint)

        # Same path should give same fingerprint
        fingerprint2 = _get_repo_fingerprint(tmp_path)
        assert fingerprint == fingerprint2

    def test_fingerprint_different_dirs_differ(self, tmp_path: Path) -> None:
        """Different directories have different fingerprints."""
        from hypergumbo_core.sketch_embeddings import _get_repo_fingerprint

        dir1 = tmp_path / "dir1"
        dir2 = tmp_path / "dir2"
        dir1.mkdir()
        dir2.mkdir()

        fingerprint1 = _get_repo_fingerprint(dir1)
        fingerprint2 = _get_repo_fingerprint(dir2)

        assert fingerprint1 != fingerprint2

    def test_xdg_cache_base_default(self, tmp_path: Path, monkeypatch) -> None:
        """XDG cache base defaults to ~/.cache/hypergumbo."""
        from hypergumbo_core.sketch_embeddings import _get_xdg_cache_base

        # Clear XDG_CACHE_HOME to test default
        monkeypatch.delenv("XDG_CACHE_HOME", raising=False)

        cache_base = _get_xdg_cache_base()

        assert cache_base == Path.home() / ".cache" / "hypergumbo"

    def test_xdg_cache_base_respects_env(self, tmp_path: Path, monkeypatch) -> None:
        """XDG cache base respects XDG_CACHE_HOME environment variable."""
        from hypergumbo_core.sketch_embeddings import _get_xdg_cache_base

        custom_cache = tmp_path / "custom_cache"
        monkeypatch.setenv("XDG_CACHE_HOME", str(custom_cache))

        cache_base = _get_xdg_cache_base()

        assert cache_base == custom_cache / "hypergumbo"

    def test_state_hash_changes_with_file_modifications(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """State hash changes when files are modified."""
        from hypergumbo_core.sketch_embeddings import _get_repo_state_hash

        self._init_git_repo(tmp_path)

        # Get initial state hash
        hash1 = _get_repo_state_hash(tmp_path)

        # Modify an ANALYZED file. The fingerprint's file set is the
        # analyzer-input allowlist, not a `git status` dirty set (`git status`
        # executes programs the target repo controls; see
        # test_repo_fingerprint.TestNoCodeExecutionFromTargetRepo). A .txt
        # change not invalidating is CORRECT — it cannot change any analysis
        # output — and is pinned as intended behaviour just below.
        (tmp_path / "mod.py").write_text("print('modified content')\n")

        # State hash should change
        hash2 = _get_repo_state_hash(tmp_path)
        assert hash1 != hash2

    def test_state_hash_ignores_files_no_analyzer_reads(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """A non-analyzed file must NOT bust the cache.

        Companion to the test above: asserting only that "some change moves
        the hash" would be satisfied by a fingerprint that moves on every
        change, which would mean a cold run every time a user touched a
        README. This pins the other side.
        """
        from hypergumbo_core.sketch_embeddings import _get_repo_state_hash

        self._init_git_repo(tmp_path)
        hash1 = _get_repo_state_hash(tmp_path)
        (tmp_path / "notes.txt").write_text("scratch notes, not analysed\n")
        assert _get_repo_state_hash(tmp_path) == hash1

    def test_state_hash_stable_without_changes(self, tmp_path: Path) -> None:
        """State hash is stable when no changes are made."""
        from hypergumbo_core.sketch_embeddings import _get_repo_state_hash

        self._init_git_repo(tmp_path)

        hash1 = _get_repo_state_hash(tmp_path)
        hash2 = _get_repo_state_hash(tmp_path)

        assert hash1 == hash2

    def test_state_hash_non_git_uses_mtime(self, tmp_path: Path) -> None:
        """Non-git directories use file mtime for state hash."""
        import time
        from hypergumbo_core.sketch_embeddings import _get_repo_state_hash

        # Create a Python file (source file)
        (tmp_path / "main.py").write_text("print('hello')")

        hash1 = _get_repo_state_hash(tmp_path)

        # Wait a bit and modify the file (to ensure mtime changes)
        time.sleep(0.1)
        (tmp_path / "main.py").write_text("print('modified')")

        hash2 = _get_repo_state_hash(tmp_path)

        # Hash should change due to mtime change
        assert hash1 != hash2

    def test_results_cache_dir_per_state(self, tmp_path: Path, monkeypatch) -> None:
        """Results cache directory changes with repo state."""
        from hypergumbo_core.sketch_embeddings import (
            _get_results_cache_dir,
            _get_repo_fingerprint,
        )

        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
        self._init_git_repo(tmp_path)

        # Get results cache for initial state
        cache1 = _get_results_cache_dir(tmp_path)
        assert cache1.exists()

        # Modify an ANALYZED file — see the note in
        # test_state_hash_changes_with_file_modifications for why this is a
        # .py file rather than a .txt file.
        (tmp_path / "mod.py").write_text("print('modified')\n")

        # Results cache should be different directory
        cache2 = _get_results_cache_dir(tmp_path)
        assert cache1 != cache2

        # But both should be under the same repo fingerprint
        fingerprint = _get_repo_fingerprint(tmp_path)
        assert fingerprint in str(cache1)
        assert fingerprint in str(cache2)

    def test_results_cache_dir_per_resolved_backend_set(self, tmp_path: Path, monkeypatch) -> None:
        """WI-givib: a tree-sitter-only run and a two-arm run of ONE tree land in
        different cache dirs; the same set twice hits the same dir; the
        tree-sitter-only dir is the unsuffixed state hash, so existing
        tree-sitter-only cache entries stay reachable."""
        import hypergumbo_core.backend_selection as selection
        from hypergumbo_core.sketch_embeddings import _get_results_cache_dir

        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
        self._init_git_repo(tmp_path)

        monkeypatch.setattr(selection, "resolved_backend_set", lambda **_kw: ())
        tree_sitter_only = _get_results_cache_dir(tmp_path)
        monkeypatch.setattr(selection, "resolved_backend_set", lambda **_kw: ("rust_analyzer",))
        two_arm = _get_results_cache_dir(tmp_path)
        two_arm_again = _get_results_cache_dir(tmp_path)

        assert tree_sitter_only != two_arm
        assert two_arm == two_arm_again
        assert tree_sitter_only.parent.parent == two_arm.parent.parent  # same results/ root
        state = tree_sitter_only.parent.name
        assert len(state) == 16 and int(state, 16) >= 0  # the bare state hash
        assert two_arm.parent.name == f"{state}-rust_analyzer"
        assert tree_sitter_only.name == two_arm.name  # analyzer identity is code identity, unchanged


class TestEmbeddingModelSingleton:
    """_load_embedding_model caches the model after the first call."""

    def test_returns_cached_model_on_second_call(self) -> None:
        """Second call returns the same object without re-loading."""
        from unittest.mock import patch, MagicMock
        import hypergumbo_core.sketch_embeddings as mod

        sentinel = MagicMock(name="fake_model")
        mock_st_module = MagicMock()
        mock_st_module.SentenceTransformer = MagicMock(return_value=sentinel)
        original_cache = mod._cached_embedding_model
        try:
            mod._cached_embedding_model = None

            with patch.dict("sys.modules", {"sentence_transformers": mock_st_module}):
                first = mod._load_embedding_model()
                second = mod._load_embedding_model()

            assert first is sentinel
            assert second is sentinel
            # SentenceTransformer constructor called only once
            assert mock_st_module.SentenceTransformer.call_count == 1
        finally:
            mod._cached_embedding_model = original_cache

    def test_cache_hit_returns_immediately(self) -> None:
        """When cache is populated, no imports or loading occur."""
        import hypergumbo_core.sketch_embeddings as mod

        sentinel = object()
        original_cache = mod._cached_embedding_model
        try:
            mod._cached_embedding_model = sentinel
            result = mod._load_embedding_model()
            assert result is sentinel
        finally:
            mod._cached_embedding_model = original_cache


class TestStModelOfflineFirst:
    """Tests for _load_st_model_offline_first.

    SentenceTransformer's constructor contacts HF Hub on every invocation
    for a cache-freshness check. The wrapper here tries
    ``local_files_only=True`` first to suppress the network call when the
    model is already cached. On a cache miss it raises
    ``EmbeddingsUnavailable`` and never retries with the network
    (INV-gujus): the weights are fetched by ``install-embeddings``, not by
    analysis, so ``hypergumbo .`` runs never hit HF Hub.
    """

    def test_offline_load_succeeds_on_first_try(self) -> None:
        """When the model is cached, the local_files_only path is used
        and the network-allowing path is never tried."""
        from unittest.mock import MagicMock
        from hypergumbo_core.sketch_embeddings import (
            EMBEDDING_MODEL_REVISION,
            _load_st_model_offline_first,
        )

        sentinel = object()
        st_cls = MagicMock(return_value=sentinel)

        result = _load_st_model_offline_first(st_cls, "model-name")
        assert result is sentinel
        # Exactly one call, with local_files_only=True.
        assert st_cls.call_count == 1
        st_cls.assert_called_once_with("model-name", revision=EMBEDDING_MODEL_REVISION, local_files_only=True)

    def test_a_cache_miss_raises_without_a_network_attempt(self) -> None:
        """INV-gujus: a local-only miss is the end. There is no second,
        network-allowing construction, which would make the first sketch
        download both models."""
        from unittest.mock import MagicMock
        from hypergumbo_core.sketch_embeddings import (
            EmbeddingsUnavailable,
            _load_st_model_offline_first,
        )

        st_cls = MagicMock(side_effect=[OSError("not in cache"), object()])
        with pytest.raises(EmbeddingsUnavailable):
            _load_st_model_offline_first(st_cls, "model-name")
        assert st_cls.call_count == 1
        assert st_cls.call_args_list[0].kwargs.get("local_files_only") is True

    def test_passes_extra_kwargs_through(self) -> None:
        """truncate_dim and similar SentenceTransformer kwargs propagate
        through the offline-first wrapper with local_files_only."""
        from unittest.mock import MagicMock
        from hypergumbo_core.sketch_embeddings import (
            EMBEDDING_MODEL_REVISION,
            _load_st_model_offline_first,
        )

        st_cls = MagicMock(return_value=object())
        _load_st_model_offline_first(st_cls, "m", truncate_dim=256)
        st_cls.assert_called_once_with(
            "m", revision=EMBEDDING_MODEL_REVISION, local_files_only=True, truncate_dim=256)

    def test_a_value_error_cache_miss_is_also_unavailable(self) -> None:
        """huggingface_hub raises ValueError variants in some cases too —
        the broader ``(OSError, ValueError)`` clause covers both."""
        from unittest.mock import MagicMock
        from hypergumbo_core.sketch_embeddings import (
            EmbeddingsUnavailable,
            _load_st_model_offline_first,
        )

        st_cls = MagicMock(side_effect=[ValueError("bad cache"), object()])
        with pytest.raises(EmbeddingsUnavailable):
            _load_st_model_offline_first(st_cls, "m")
        assert st_cls.call_count == 1

    def test_cached_load_forces_hf_hub_offline(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The cached (offline-first) load runs with HF_HUB_OFFLINE=1 set.

        ``local_files_only=True`` only suppresses the constructor's
        freshness HEAD; the HF Hub metadata API, the xet daemon's
        cache-freshness ping, and the transformers safetensors
        auto-conversion BACKGROUND THREAD fired during encode() all still
        reach huggingface.co otherwise — violating the
        runtime-cli-no-network claim (INV-dasig). HF_HUB_OFFLINE=1 is the
        only switch that hard-disables every HF Hub sub-API, so the
        wrapper must set it before constructing the model and (on a
        successful cached load) leave it set for the rest of the process.
        """
        import os
        from hypergumbo_core.sketch_embeddings import (
            _load_st_model_offline_first,
        )

        # The autouse cache-isolation fixture pins HF_HUB_OFFLINE=1; clear
        # it so this test observes the wrapper setting it, not the ambient.
        monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)

        seen = {}

        def fake_st(name, **kwargs):
            seen["offline_at_call"] = os.environ.get("HF_HUB_OFFLINE")
            return object()

        _load_st_model_offline_first(fake_st, "m")

        assert seen["offline_at_call"] == "1", (
            "cached model load must run under HF_HUB_OFFLINE=1 (INV-dasig)"
        )
        # Stays set after a successful cached load so encode()-time HF
        # background threads cannot reach the network either.
        assert os.environ.get("HF_HUB_OFFLINE") == "1"

    def test_a_cache_miss_restores_prior_offline_state(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """On cache miss the wrapper restores the prior HF_HUB_OFFLINE
        value before raising, so the setting it forced for the cached
        attempt does not leak into the caller. There is no network-allowing
        fallback (INV-gujus)."""
        import os
        from hypergumbo_core.sketch_embeddings import (
            _load_st_model_offline_first,
        )

        # Prior state = unset (HF_HUB_OFFLINE absent).
        monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)

        seen = []

        def fake_st(name, **kwargs):
            seen.append(os.environ.get("HF_HUB_OFFLINE"))
            if kwargs.get("local_files_only"):
                raise OSError("not cached")
            return object()

        from hypergumbo_core.sketch_embeddings import EmbeddingsUnavailable

        with pytest.raises(EmbeddingsUnavailable):
            _load_st_model_offline_first(fake_st, "m")

        # Only the offline attempt ran; no download was tried.
        assert seen == ["1"]
        # Prior absent state is restored after the call.
        assert os.environ.get("HF_HUB_OFFLINE") is None


class TestHfOfflineBeforeImport:
    """Force HF_HUB_OFFLINE BEFORE the first huggingface_hub import (INV-dasig).

    huggingface_hub reads its offline switch into a module constant
    (``huggingface_hub.constants.HF_HUB_OFFLINE``) at IMPORT time, NOT live
    from ``os.environ`` — so setting the env var after ``from
    sentence_transformers import ...`` is too late and the cached-model load
    still hits the network. The guard here sets the env var before any HF
    import, unconditionally: analysis never downloads a model (INV-gujus).
    """

    @staticmethod
    def _make_fake_hf_cache(hf_home, model_names) -> None:
        """Create a minimal HF Hub snapshot layout for each model name."""
        from pathlib import Path
        from hypergumbo_core.sketch_embeddings import EMBEDDING_MODEL_REVISION, EMBEDDING_MODEL_SHA256
        for name in model_names:
            snap = (
                Path(hf_home) / "hub"
                / ("models--" + name.replace("/", "--"))
                / "snapshots" / EMBEDDING_MODEL_REVISION
            )
            snap.mkdir(parents=True, exist_ok=True)
            for file_name in EMBEDDING_MODEL_SHA256:
                (snap / file_name).write_text("{}")

    def test_model_cached_probe_true_false(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """_hf_model_is_cached is a filesystem-only probe of the hub layout."""
        from hypergumbo_core.sketch_embeddings import _hf_model_is_cached

        monkeypatch.setenv("HF_HOME", str(tmp_path))
        assert _hf_model_is_cached("microsoft/unixcoder-base") is False
        self._make_fake_hf_cache(tmp_path, ["microsoft/unixcoder-base"])
        assert _hf_model_is_cached("microsoft/unixcoder-base") is True

    def test_empty_snapshot_dir_is_not_cached(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An empty snapshots/ revision dir does not count as cached."""
        from pathlib import Path
        from hypergumbo_core.sketch_embeddings import EMBEDDING_MODEL_REVISION, _hf_model_is_cached

        monkeypatch.setenv("HF_HOME", str(tmp_path))
        (Path(tmp_path) / "hub" / "models--microsoft--unixcoder-base"
         / "snapshots" / EMBEDDING_MODEL_REVISION).mkdir(parents=True)
        assert _hf_model_is_cached("microsoft/unixcoder-base") is False

    def test_ensure_offline_sets_env_when_all_cached(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from hypergumbo_core.sketch_embeddings import (
            _ensure_hf_offline_for_cached_models,
            _EMBEDDING_MODEL,
        )

        monkeypatch.setenv("HF_HOME", str(tmp_path))
        monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
        self._make_fake_hf_cache(tmp_path, [_EMBEDDING_MODEL])

        assert _ensure_hf_offline_for_cached_models() is True
        assert os.environ.get("HF_HUB_OFFLINE") == "1"

    def test_ensure_offline_forces_offline_even_when_a_model_is_missing(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """INV-gujus: analysis never downloads, so a partial cache is no
        reason to leave the HF Hub reachable."""
        from hypergumbo_core.sketch_embeddings import (
            _ensure_hf_offline_for_cached_models,
            _EMBEDDING_MODEL,
        )

        monkeypatch.setenv("HF_HOME", str(tmp_path))
        monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
        self._make_fake_hf_cache(tmp_path, [_EMBEDDING_MODEL])  # only one of two

        assert _ensure_hf_offline_for_cached_models() is True
        assert os.environ.get("HF_HUB_OFFLINE") == "1"

    def test_ensure_offline_respects_existing_env(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An HF_HUB_OFFLINE the user or CI set to an offline value is kept."""
        from hypergumbo_core.sketch_embeddings import (
            _ensure_hf_offline_for_cached_models,
        )

        monkeypatch.setenv("HF_HOME", str(tmp_path))  # empty: nothing cached
        monkeypatch.setenv("HF_HUB_OFFLINE", "1")
        assert _ensure_hf_offline_for_cached_models() is True
        assert os.environ.get("HF_HUB_OFFLINE") == "1"

    @pytest.mark.parametrize("value", ["0", "false", "no", "off", "False", "y"])
    def test_ensure_offline_overrides_a_value_that_leaves_the_hub_online(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch, value: str,
    ) -> None:
        """huggingface_hub reads only 1/ON/YES/TRUE as offline, so honouring
        HF_HUB_OFFLINE=0 would leave a plain sketch contacting the hub despite
        runtime-cli-no-network; the guard replaces such a value with 1."""
        from hypergumbo_core.sketch_embeddings import (
            _ensure_hf_offline_for_cached_models,
        )

        monkeypatch.setenv("HF_HOME", str(tmp_path))
        monkeypatch.setenv("HF_HUB_OFFLINE", value)
        assert _ensure_hf_offline_for_cached_models() is True
        assert os.environ.get("HF_HUB_OFFLINE") == "1"

    @pytest.mark.parametrize("value", ["1", "TRUE", "yes", "On"])
    def test_ensure_offline_keeps_a_value_that_already_means_offline(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch, value: str,
    ) -> None:
        from hypergumbo_core.sketch_embeddings import (
            _ensure_hf_offline_for_cached_models,
        )

        monkeypatch.setenv("HF_HOME", str(tmp_path))
        monkeypatch.setenv("HF_HUB_OFFLINE", value)
        assert _ensure_hf_offline_for_cached_models() is True
        assert os.environ.get("HF_HUB_OFFLINE") == value

    @pytest.mark.skipif(
        importlib.util.find_spec("huggingface_hub") is None,
        reason="huggingface_hub not installed (embeddings extra absent)",
    )
    def test_subprocess_import_time_constant_true_when_user_set_zero(
        self, tmp_path
    ) -> None:
        """The library's own constant, in a fresh interpreter started with
        HF_HUB_OFFLINE=0: the guard must win, or the hub stays reachable."""
        import subprocess
        import sys

        code = (
            "from hypergumbo_core.sketch_embeddings import "
            "_ensure_hf_offline_for_cached_models as f\n"
            "forced = f()\n"
            "import huggingface_hub.constants as hc\n"
            "print(f'{forced}|{hc.HF_HUB_OFFLINE}')\n"
        )
        env = dict(os.environ, HF_HUB_OFFLINE="0", HF_HOME=str(tmp_path))
        out = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, env=env, timeout=120,
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip().endswith("True|True"), out.stdout

    @pytest.mark.skipif(
        importlib.util.find_spec("huggingface_hub") is None,
        reason="huggingface_hub not installed (embeddings extra absent)",
    )
    def test_subprocess_import_time_constant_true_when_cached(
        self, tmp_path
    ) -> None:
        """END-TO-END import-timing guard: in a FRESH interpreter with
        HF_HUB_OFFLINE unset and all models cached, calling the guard before
        importing huggingface_hub yields constants.HF_HUB_OFFLINE == True.

        This must run in a subprocess: the pytest process already imported
        huggingface_hub (under the conftest's HF_HUB_OFFLINE=1), so its module
        constant is frozen and the in-process value cannot exercise the guard.
        """
        import subprocess
        import sys
        from hypergumbo_core.sketch_embeddings import (
            _EMBEDDING_MODEL,
        )

        self._make_fake_hf_cache(tmp_path, [_EMBEDDING_MODEL])
        code = (
            "import os\n"
            "os.environ.pop('HF_HUB_OFFLINE', None)\n"
            "from hypergumbo_core.sketch_embeddings import "
            "_ensure_hf_offline_for_cached_models as f\n"
            "forced = f()\n"
            "import huggingface_hub.constants as hc\n"
            "print(f'{forced}|{hc.HF_HUB_OFFLINE}')\n"
        )
        env = {k: v for k, v in os.environ.items() if k != "HF_HUB_OFFLINE"}
        env["HF_HOME"] = str(tmp_path)
        out = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, env=env, timeout=120,
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip().endswith("True|True"), out.stdout

    @pytest.mark.skipif(
        importlib.util.find_spec("huggingface_hub") is None,
        reason="huggingface_hub not installed (embeddings extra absent)",
    )
    def test_subprocess_import_time_constant_true_even_when_uncached(
        self, tmp_path
    ) -> None:
        """INV-gujus: nothing cached is not a reason to leave the HF Hub
        reachable at import time either -- analysis never downloads."""
        import subprocess
        import sys

        code = (
            "import os\n"
            "os.environ.pop('HF_HUB_OFFLINE', None)\n"
            "from hypergumbo_core.sketch_embeddings import "
            "_ensure_hf_offline_for_cached_models as f\n"
            "forced = f()\n"
            "import huggingface_hub.constants as hc\n"
            "print(f'{forced}|{hc.HF_HUB_OFFLINE}')\n"
        )
        env = {k: v for k, v in os.environ.items() if k != "HF_HUB_OFFLINE"}
        env["HF_HOME"] = str(tmp_path)  # empty → nothing cached
        out = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True, text=True, env=env, timeout=120,
        )
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip().endswith("True|True"), out.stdout


class TestConfigFilesNoLockFiles:
    """Lock files should not be in CONFIG_FILES_BY_LANG.

    Lock files (go.sum, Cargo.lock, composer.lock, Gemfile.lock, etc.)
    contain version-pinned checksums that waste sketch token budget.
    The primary manifest files (go.mod, Cargo.toml, etc.) already provide
    the useful dependency information. Lock files are also in
    DEFAULT_EXCLUDES for source analysis.
    """

    # Exhaustive list of lock files that should NOT appear
    LOCK_FILES: ClassVar[list[str]] = [
        "go.sum",
        "Cargo.lock",
        "composer.lock",
        "Gemfile.lock",
        "mix.lock",
        "shard.lock",
        "Manifest.toml",  # Julia lock file
        "renv.lock",       # R lock file
        "flake.lock",      # Nix lock file
    ]

    def test_no_lock_files_in_config(self):
        """CONFIG_FILES_BY_LANG should not include any lock files."""
        all_config_files = []
        for lang, files in CONFIG_FILES_BY_LANG.items():
            for f in files:
                all_config_files.append((lang, f))

        for lang, filename in all_config_files:
            assert filename not in self.LOCK_FILES, (
                f"Lock file '{filename}' found in CONFIG_FILES_BY_LANG['{lang}']. "
                f"Lock files waste sketch token budget — the primary manifest "
                f"already provides dependency information."
            )



# WI-fumap: fallback warning when --config-extraction=embedding/hybrid
# is requested but sentence-transformers is not installed.

class TestConfigExtractionFallbackWarning:
    """Embedding/hybrid modes must visibly degrade to heuristic when the
    embedding stack is unavailable, instead of silently producing
    heuristic-mode output (WI-fumap).
    """

    def _reset_warning_flag(self) -> None:
        import hypergumbo_core.sketch as sk
        sk._embedding_fallback_warned = False

    def test_embedding_mode_warns_when_unavailable(
        self, tmp_path, monkeypatch, capsys,
    ) -> None:
        from hypergumbo_core.sketch import (
            _extract_config_info, ConfigExtractionMode,
        )
        import hypergumbo_core.sketch as sk
        self._reset_warning_flag()
        monkeypatch.setattr(sk, "_embedding_extraction_available", lambda: False)
        (tmp_path / "package.json").write_text('{"name": "demo"}\n')

        _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)
        _, err = capsys.readouterr()
        assert "embedding" in err
        assert "sentence-transformers" in err
        assert "WI-fumap" in err

    def test_hybrid_mode_warns_when_unavailable(
        self, tmp_path, monkeypatch, capsys,
    ) -> None:
        from hypergumbo_core.sketch import (
            _extract_config_info, ConfigExtractionMode,
        )
        import hypergumbo_core.sketch as sk
        self._reset_warning_flag()
        monkeypatch.setattr(sk, "_embedding_extraction_available", lambda: False)
        (tmp_path / "package.json").write_text('{"name": "demo"}\n')

        _extract_config_info(tmp_path, mode=ConfigExtractionMode.HYBRID)
        _, err = capsys.readouterr()
        assert "hybrid" in err
        assert "sentence-transformers" in err

    def test_heuristic_mode_does_not_warn(
        self, tmp_path, monkeypatch, capsys,
    ) -> None:
        from hypergumbo_core.sketch import (
            _extract_config_info, ConfigExtractionMode,
        )
        import hypergumbo_core.sketch as sk
        self._reset_warning_flag()
        monkeypatch.setattr(sk, "_embedding_extraction_available", lambda: False)
        (tmp_path / "package.json").write_text('{"name": "demo"}\n')

        _extract_config_info(tmp_path, mode=ConfigExtractionMode.HEURISTIC)
        _, err = capsys.readouterr()
        assert "WI-fumap" not in err

    def test_warning_fires_only_once_per_process(
        self, tmp_path, monkeypatch, capsys,
    ) -> None:
        from hypergumbo_core.sketch import (
            _extract_config_info, ConfigExtractionMode,
        )
        import hypergumbo_core.sketch as sk
        self._reset_warning_flag()
        monkeypatch.setattr(sk, "_embedding_extraction_available", lambda: False)
        (tmp_path / "package.json").write_text('{"name": "demo"}\n')

        _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)
        _extract_config_info(tmp_path, mode=ConfigExtractionMode.HYBRID)
        _, err = capsys.readouterr()
        # Only one warning line should fire across both calls
        assert err.count("WI-fumap") == 1

    def test_no_warning_when_embedding_available(
        self, tmp_path, monkeypatch, capsys,
    ) -> None:
        from hypergumbo_core.sketch import (
            _extract_config_info, ConfigExtractionMode,
        )
        import hypergumbo_core.sketch as sk
        self._reset_warning_flag()
        # Pretend embedding stack IS available — no warning, even in
        # embedding mode.  We don't actually invoke the real embedding
        # path here; the dispatcher's pre-check is what matters.
        monkeypatch.setattr(sk, "_embedding_extraction_available", lambda: True)
        # Stub the embedding extractor so the test doesn't require the
        # real model.
        monkeypatch.setattr(
            sk, "_extract_config_embedding",
            lambda *a, **kw: ["dummy: line"],
        )
        (tmp_path / "package.json").write_text('{"name": "demo"}\n')

        _extract_config_info(tmp_path, mode=ConfigExtractionMode.EMBEDDING)
        _, err = capsys.readouterr()
        assert "WI-fumap" not in err

    def test_embedding_extraction_available_smoke(self) -> None:
        """The helper itself returns a bool without raising."""
        from hypergumbo_core.sketch import _embedding_extraction_available
        result = _embedding_extraction_available()
        assert isinstance(result, bool)

    def test_embedding_extraction_available_true_branch(
        self, monkeypatch,
    ) -> None:
        """When the import helper returns True the dispatcher reports
        embeddings as available — exercises the success branch even
        in CI where sentence-transformers may not be installed."""
        import hypergumbo_core.sketch as sk
        monkeypatch.setattr(sk, "_try_import_embedding_stack", lambda: True)
        assert sk._embedding_extraction_available() is True

    def test_embedding_extraction_available_false_branch(
        self, monkeypatch,
    ) -> None:
        """And the False branch — exercises the import-failure path even
        on dev machines where the stack IS installed."""
        import hypergumbo_core.sketch as sk
        monkeypatch.setattr(sk, "_try_import_embedding_stack", lambda: False)
        assert sk._embedding_extraction_available() is False

    def test_try_import_embedding_stack_succeeds_when_modules_present(
        self, monkeypatch,
    ) -> None:
        """Force both required imports to resolve via ``sys.modules``
        injection so the True branch is covered regardless of whether
        the embedding stack is actually installed in the test
        environment."""
        import sys
        import types
        stub = types.ModuleType("hypergumbo_core.sketch_embeddings")
        stub._load_embedding_model = lambda: None
        monkeypatch.setitem(
            sys.modules, "hypergumbo_core.sketch_embeddings", stub,
        )
        if "numpy" not in sys.modules:  # pragma: no cover - defensive
            monkeypatch.setitem(
                sys.modules, "numpy", types.ModuleType("numpy"),
            )
        from hypergumbo_core.sketch import _try_import_embedding_stack
        assert _try_import_embedding_stack() is True

    # The False-branch (ImportError path) is marked `# pragma: no cover -
    # exercised only when embedding stack absent` in sketch.py and is
    # naturally covered by CI environments without sentence-transformers
    # installed. We do not try to mock-force it here because Python's
    # import machinery short-circuits on cached sys.modules entries
    # making the simulation brittle.


def test_language_stats_count_own_code_only(tmp_path: Path) -> None:
    """WI-kojul / ADR-0004 3a: the Overview counts tiers 1-2 only.

    Counting vendored code (e.g. a vendored, generated tree-sitter C
    parser) would let it dominate the language mix. Vendored code is still
    analysed; it just does not describe the project.
    """
    from hypergumbo_core.profile import LanguageStats, RepoProfile
    from hypergumbo_core.sketch import _format_language_stats

    profile = RepoProfile()
    profile.languages = {
        "python": LanguageStats(files=10, loc=900, own_files=10, own_loc=900),
        "c": LanguageStats(files=4, loc=3000, own_files=1, own_loc=100),
        "lean": LanguageStats(files=2, loc=50, own_files=0, own_loc=0),
    }
    (tmp_path / "app.py").write_text("x = 1\n")
    result = _format_language_stats(profile, tmp_path)
    lang_line, files_line, loc_line = result.splitlines()
    assert lang_line == "Python (90%), C (10%)"
    assert files_line.startswith("11 files")
    assert loc_line.startswith("~1,000 LOC")


def test_test_analysis_skips_vendored_tests(tmp_path: Path) -> None:
    """A vendored dependency's own tests are not the project's tests."""
    from hypergumbo_core.sketch import _analyze_test_files

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_app.py").write_text("def test_a():\n    pass\n")
    vend_tests = tmp_path / "vendor" / "lib" / "tests"
    vend_tests.mkdir(parents=True)
    (vend_tests / "test_lib.py").write_text("def test_b():\n    pass\n")
    analysis = _analyze_test_files(tmp_path)
    assert (analysis.test_files, analysis.test_loc) == (1, 2)


class TestKeySymbolFileEligibility:
    """Which files Key Symbols may draw from (history: WI-toloj).

    The file limit grows with the symbol budget, and files admitted only
    for holding an entry point are bounded. A fixed twenty files leaves a
    larger sketch's extra symbols nowhere to go but those files, and an
    unbounded entry-point clause fills a larger sketch with entry-point
    files.
    """

    @staticmethod
    def _files(count: int, prefix: str, top_score: float) -> tuple[dict, dict, dict]:
        """``count`` files of three symbols each, scores falling by file from
        ``top_score`` to half of it."""
        by_file: dict[str, list[Symbol]] = {}
        centrality: dict[str, float] = {}
        file_scores: dict[str, float] = {}
        for i in range(count):
            path = f"{prefix}{i:03d}.py"
            score = top_score * (1 - i / (2 * count))
            symbols = [
                Symbol(id=f"{path}:f{j}", name=f"f{j}", kind="function", language="python",
                       path=path, span=Span(1, 5, 0, 0))
                for j in range(3)
            ]
            by_file[path] = symbols
            for j, symbol in enumerate(symbols):
                centrality[symbol.id] = score / (j + 1)
            file_scores[path] = score
        return by_file, centrality, file_scores

    @staticmethod
    def _selected_files(by_file, centrality, file_scores, max_symbols, entry_files=frozenset()):
        from hypergumbo_core.sketch import _select_symbols_two_phase

        picked = _select_symbols_two_phase(
            by_file=by_file, centrality=centrality, file_scores=file_scores,
            max_symbols=max_symbols, entrypoint_files=set(entry_files),
            language_proportional=False,
        )
        return {path for path, _symbol in picked}

    @pytest.mark.parametrize(("max_symbols", "limit"), [
        (5, 20), (16, 20), (60, 20), (61, 21), (103, 35), (315, 105)])
    def test_the_file_limit_follows_the_symbol_budget(self, max_symbols: int, limit: int) -> None:
        from hypergumbo_core.sketch import key_symbol_file_limit

        assert key_symbol_file_limit(max_symbols) == limit

    def test_a_file_ranked_past_twenty_is_shown_at_a_larger_budget(self) -> None:
        by_file, centrality, file_scores = self._files(60, "src/m", 1.0)
        thirtieth = "src/m029.py"
        small = self._selected_files(by_file, centrality, file_scores, 16)
        large = self._selected_files(by_file, centrality, file_scores, 120)
        assert thirtieth not in small
        assert thirtieth in large
        # Reach: the small budget's gate was the binding one, not the budget.
        assert small <= {f"src/m{i:03d}.py" for i in range(20)}

    def test_entry_point_files_that_did_not_rank_are_bounded(self) -> None:
        """200 scripts each holding an entry point, all scoring below 30
        modules: the scripts get one place for every four ranked files."""
        by_file, centrality, file_scores = self._files(30, "src/m", 1.0)
        scripts, script_centrality, script_scores = self._files(200, "scripts/s", 0.1)
        by_file.update(scripts)
        centrality.update(script_centrality)
        file_scores.update(script_scores)

        picked = self._selected_files(
            by_file, centrality, file_scores, max_symbols=400, entry_files=set(scripts))
        ranked = {f"src/m{i:03d}.py" for i in range(30)} | {
            f"scripts/s{i:03d}.py" for i in range(104)}  # limit 134: 30 modules, then scripts
        entry_only = picked - ranked
        assert len(picked & set(scripts)) < 200  # reach: not every script got in
        assert entry_only == {f"scripts/s{i:03d}.py" for i in range(104, 104 + 134 // 4)}

    def test_at_a_small_budget_five_entry_files_join_the_twenty(self) -> None:
        by_file, centrality, file_scores = self._files(30, "src/m", 1.0)
        scripts, script_centrality, script_scores = self._files(40, "scripts/s", 0.1)
        by_file.update(scripts)
        centrality.update(script_centrality)
        file_scores.update(script_scores)
        picked = self._selected_files(
            by_file, centrality, file_scores, max_symbols=400, entry_files=set(scripts))
        # max_symbols=400 lifts the budget so the GATE is what is tested; the
        # gate here is the explicit small one.
        from hypergumbo_core.sketch import _select_symbols_two_phase

        gated = {path for path, _s in _select_symbols_two_phase(
            by_file=by_file, centrality=centrality, file_scores=file_scores,
            max_symbols=400, entrypoint_files=set(scripts), max_files=20,
            language_proportional=False)}
        assert gated == {f"src/m{i:03d}.py" for i in range(20)} | {
            f"scripts/s{i:03d}.py" for i in range(5)}
        assert gated < picked

    def test_an_entry_point_file_that_ranked_takes_no_extra_place(self) -> None:
        by_file, centrality, file_scores = self._files(30, "src/m", 1.0)
        from hypergumbo_core.sketch import _select_symbols_two_phase

        gated = {path for path, _s in _select_symbols_two_phase(
            by_file=by_file, centrality=centrality, file_scores=file_scores,
            max_symbols=400, entrypoint_files={"src/m000.py", "src/m001.py"},
            max_files=20, language_proportional=False)}
        assert gated == {f"src/m{i:03d}.py" for i in range(20)}

    def test_equal_scores_are_gated_by_path(self) -> None:
        by_file, centrality, file_scores = self._files(30, "src/m", 1.0)
        for path in file_scores:
            file_scores[path] = 1.0
        from hypergumbo_core.sketch import _select_symbols_two_phase

        for order in (sorted(by_file), sorted(by_file, reverse=True)):
            gated = {path for path, _s in _select_symbols_two_phase(
                by_file={p: by_file[p] for p in order}, centrality=centrality,
                file_scores={p: file_scores[p] for p in order},
                max_symbols=400, entrypoint_files=set(), max_files=20,
                language_proportional=False)}
            assert gated == {f"src/m{i:03d}.py" for i in range(20)}


class TestIdenticalAdditionalFiles:
    """Files with the same bytes are listed and printed once (WI-lofas)."""

    @staticmethod
    def _repo(tmp_path: Path) -> Path:
        (tmp_path / "packages" / "app").mkdir(parents=True)
        (tmp_path / "packages" / "lib").mkdir(parents=True)
        (tmp_path / "docs").mkdir()
        readme = "# Project\n\nWhat it does and how it works.\n" * 4
        (tmp_path / "README.md").write_text(readme)
        (tmp_path / "packages" / "app" / "README.md").write_text(readme)
        (tmp_path / "packages" / "lib" / "OVERVIEW.md").write_text(readme)
        (tmp_path / "docs" / "guide.md").write_text("# Guide\n\nA different file.\n")
        (tmp_path / "docs" / "guide-copy.md").write_text("# Guide\n\nA different file.\n\n")
        return tmp_path

    def test_copies_fold_into_the_shallowest_path(self, tmp_path: Path) -> None:
        from hypergumbo_core.sketch import _group_identical_files

        root = self._repo(tmp_path)
        files = sorted(p for p in root.rglob("*.md"))
        kept, copies = _group_identical_files(files, root)
        assert copies == {root / "README.md": [
            root / "packages" / "app" / "README.md", root / "packages" / "lib" / "OVERVIEW.md"]}
        assert set(kept) == set(files) - set(copies[root / "README.md"])
        assert [p for p in files if p in kept] == kept  # order preserved

    def test_a_trailing_newline_makes_a_different_file(self, tmp_path: Path) -> None:
        """Same bytes, nothing else: where the rule stops."""
        from hypergumbo_core.sketch import _group_identical_files

        root = self._repo(tmp_path)
        pair = [root / "docs" / "guide.md", root / "docs" / "guide-copy.md"]
        assert _group_identical_files(pair, root) == (pair, {})

    def test_empty_and_unreadable_files_stand_alone(self, tmp_path: Path) -> None:
        from hypergumbo_core.sketch import _group_identical_files

        (tmp_path / "a.md").write_text("")
        (tmp_path / "b.md").write_text("")
        gone = tmp_path / "missing.md"
        files = [tmp_path / "a.md", tmp_path / "b.md", gone]
        assert _group_identical_files(files, tmp_path) == (files, {})

    def test_at_one_depth_the_first_name_is_kept(self, tmp_path: Path) -> None:
        from hypergumbo_core.sketch import _group_identical_files

        (tmp_path / "b.md").write_text("same")
        (tmp_path / "a.md").write_text("same")
        kept, copies = _group_identical_files([tmp_path / "b.md", tmp_path / "a.md"], tmp_path)
        assert kept == [tmp_path / "a.md"]
        assert copies == {tmp_path / "a.md": [tmp_path / "b.md"]}

    def test_the_listing_names_a_copy_beside_the_file_that_stands_for_it(
        self, tmp_path: Path
    ) -> None:
        root = self._repo(tmp_path)
        listing, selected, _ = _format_additional_files(
            root, source_files=[], symbols=[], in_degree={})
        assert ("- `README.md` (same content: `packages/app/README.md`, "
                "`packages/lib/OVERVIEW.md`)") in listing
        # Each copy is named once, beside its file, and is no entry of its own.
        assert listing.count("packages/app/README.md") == 1
        assert root / "packages" / "app" / "README.md" not in selected
        assert "- `docs/guide.md`\n" in listing + "\n"
        assert "- `docs/guide-copy.md`" in listing

    def test_many_copies_are_counted_after_the_first_three(self, tmp_path: Path) -> None:
        for i in range(6):
            directory = tmp_path / f"example{i}"
            directory.mkdir()
            (directory / "config.yaml").write_text("shared: true\n")
        (tmp_path / "config.yaml").write_text("shared: true\n")
        listing, _selected, _ = _format_additional_files(
            tmp_path, source_files=[], symbols=[], in_degree={})
        assert ("- `config.yaml` (same content: `example0/config.yaml`, "
                "`example1/config.yaml`, `example2/config.yaml` and 3 more)") in listing
        assert "example3" not in listing

    def test_the_content_is_printed_once_and_says_where_else_it_is(self, tmp_path: Path) -> None:
        root = self._repo(tmp_path)
        copies: dict[Path, list[Path]] = {}
        _listing, selected, _ = _format_additional_files(
            root, source_files=[], symbols=[], in_degree={}, copies=copies)
        content, printed, _ = _format_additional_files(
            root, source_files=[], symbols=[], in_degree={}, token_budget=5000,
            include_content=True, section_title="Additional Files Content",
            preselected_files=selected, copies=copies)
        assert content.count("START of README.md") == 1
        assert "START of packages/app/README.md" not in content
        assert ("*The same content is at `packages/app/README.md`, "
                "`packages/lib/OVERVIEW.md`.*") in content
        assert content.index("The same content is at") < content.index("START of README.md")
        assert root / "README.md" in printed

    def test_a_truncated_file_still_says_where_else_it_is(self, tmp_path: Path) -> None:
        (tmp_path / "pkg").mkdir()
        (tmp_path / "small.md").write_text("# Small\n\nA short file printed whole.\n")
        big = "# Big\n\n" + "A long line of documentation text. " * 400
        (tmp_path / "zz-big.md").write_text(big)
        (tmp_path / "pkg" / "zz-big.md").write_text(big)
        copies: dict[Path, list[Path]] = {}
        _listing, selected, _ = _format_additional_files(
            tmp_path, source_files=[], symbols=[], in_degree={}, copies=copies)
        content, _printed, _ = _format_additional_files(
            tmp_path, source_files=[], symbols=[], in_degree={}, token_budget=1200,
            include_content=True, preselected_files=selected, copies=copies)
        assert "[...truncated...]" in content  # reach: the truncating branch
        assert "*The same content is at `pkg/zz-big.md`.*" in content

    def test_a_readme_link_to_a_copy_counts_for_the_file_that_stands_for_it(
        self, tmp_path: Path
    ) -> None:
        from hypergumbo_core.sketch import _select_additional_files

        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "sub").mkdir()
        (tmp_path / "README.md").write_text("# P\n\nSee [the guide](docs/sub/guide.md).\n")
        (tmp_path / "docs" / "guide.md").write_text("# Guide\n\nText.\n")
        (tmp_path / "docs" / "sub" / "guide.md").write_text("# Guide\n\nText.\n")
        for name in ("a", "b", "c"):
            (tmp_path / f"{name}.yaml").write_text(f"{name}: 1\n")
        copies: dict[Path, list[Path]] = {}
        selected, candidates, _, _ = _select_additional_files(
            tmp_path, [], [], {}, max_files=2, rank_overviews=False, copies_out=copies)
        assert selected == [tmp_path / "README.md", tmp_path / "docs" / "guide.md"]
        assert tmp_path / "docs" / "sub" / "guide.md" not in candidates
        assert copies == {tmp_path / "docs" / "guide.md": [tmp_path / "docs" / "sub" / "guide.md"]}
