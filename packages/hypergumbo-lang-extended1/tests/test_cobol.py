# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for COBOL analyzer."""
from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_lang_extended1.cobol import analyze_cobol, find_cobol_files, is_cobol_tree_sitter_available


class TestCobolUtilities:
    """Tests for COBOL utility functions."""

    def test_availability_check(self) -> None:
        """Availability check returns a boolean."""
        assert isinstance(is_cobol_tree_sitter_available(), bool)

    def test_find_cobol_files(self, tmp_path: Path) -> None:
        """Finds COBOL files by extension."""
        (tmp_path / "hello.cob").write_text("IDENTIFICATION DIVISION.")
        (tmp_path / "util.cbl").write_text("IDENTIFICATION DIVISION.")
        (tmp_path / "readme.md").write_text("# Docs")
        files = list(find_cobol_files(tmp_path))
        names = {f.name for f in files}
        assert "hello.cob" in names
        assert "util.cbl" in names
        assert "readme.md" not in names


class TestAnalyzeCOBOL:
    """Tests for analyze_cobol function."""

    def test_detects_program(self, tmp_path: Path) -> None:
        """Should detect COBOL programs."""
        (tmp_path / "hello.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HELLO-WORLD.
       PROCEDURE DIVISION.
           DISPLAY "HELLO".
           STOP RUN.
""")

        result = analyze_cobol(tmp_path)

        assert not result.skipped
        programs = [s for s in result.symbols if s.kind == "program"]
        assert len(programs) == 1
        assert programs[0].name == "HELLO-WORLD"

    def test_detects_paragraphs(self, tmp_path: Path) -> None:
        """Should detect COBOL paragraphs."""
        (tmp_path / "calc.cbl").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALC-PROG.
       PROCEDURE DIVISION.
       MAIN-PARA.
           DISPLAY "MAIN".
       INIT-PARA.
           DISPLAY "INIT".
       CALC-PARA.
           DISPLAY "CALC".
""")

        result = analyze_cobol(tmp_path)

        paragraphs = [s for s in result.symbols if s.kind == "paragraph"]
        names = [p.name for p in paragraphs]
        assert "MAIN-PARA" in names
        assert "INIT-PARA" in names
        assert "CALC-PARA" in names

    def test_detects_data_items(self, tmp_path: Path) -> None:
        """Should detect COBOL data items."""
        (tmp_path / "data.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. DATA-PROG.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-NAME PIC X(20).
       01 WS-AGE PIC 9(3).
       PROCEDURE DIVISION.
           STOP RUN.
""")

        result = analyze_cobol(tmp_path)

        data_items = [s for s in result.symbols if s.kind == "data"]
        names = [d.name for d in data_items]
        assert "WS-NAME" in names
        assert "WS-AGE" in names
        # Check level number is captured
        ws_name = next(d for d in data_items if d.name == "WS-NAME")
        assert ws_name.meta.get("level") == "01"

    def test_detects_sections(self, tmp_path: Path) -> None:
        """Should detect COBOL sections."""
        (tmp_path / "sections.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECTION-TEST.
       PROCEDURE DIVISION.
       MAIN-SECTION SECTION.
       MAIN-PARA.
           DISPLAY "MAIN".
       INIT-SECTION SECTION.
       INIT-PARA.
           DISPLAY "INIT".
""")

        result = analyze_cobol(tmp_path)

        sections = [s for s in result.symbols if s.kind == "section"]
        names = [s.name for s in sections]
        assert "MAIN-SECTION" in names
        assert "INIT-SECTION" in names

    def test_detects_perform_edges(self, tmp_path: Path) -> None:
        """Should detect PERFORM calls between paragraphs."""
        (tmp_path / "perform.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PERFORM-TEST.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM INIT-PARA.
           PERFORM CALC-PARA.
           STOP RUN.
       INIT-PARA.
           DISPLAY "INIT".
       CALC-PARA.
           DISPLAY "CALC".
""")

        result = analyze_cobol(tmp_path)

        perform_edges = [e for e in result.edges if e.meta.get("call_type") == "perform"]
        assert len(perform_edges) >= 2
        targets = [e.dst for e in perform_edges]
        # Targets are now full symbol IDs (resolved or external)
        assert any("INIT-PARA" in t for t in targets)
        assert any("CALC-PARA" in t for t in targets)
        # Verify resolved calls have higher confidence
        for edge in perform_edges:
            if "external" not in edge.dst:
                assert edge.confidence > 0.70  # Resolved has higher confidence

    def test_detects_call_edges(self, tmp_path: Path) -> None:
        """Should detect CALL statements to external programs."""
        (tmp_path / "caller.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER-PROG.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL "SUB-PROG" USING WS-DATA.
           CALL "UTIL-PROG".
           STOP RUN.
""")

        result = analyze_cobol(tmp_path)

        call_edges = [e for e in result.edges if e.meta.get("call_type") == "call"]
        assert len(call_edges) >= 2
        targets = [e.dst for e in call_edges]
        # External calls have format cobol:external:{name}:program
        assert any("SUB-PROG" in t for t in targets)
        assert any("UTIL-PROG" in t for t in targets)
        # External calls have lower confidence (0.70)
        for edge in call_edges:
            if "external" in edge.dst:
                assert edge.confidence == 0.50

    def test_handles_cpy_copybooks(self, tmp_path: Path) -> None:
        """Should analyze COBOL copybook files when they have full program structure."""
        # Note: Standalone copybook fragments without IDENTIFICATION DIVISION
        # cannot be parsed by tree-sitter. Copybooks with full structure work.
        (tmp_path / "customer.cpy").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CUSTOMER-CPY.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 CUSTOMER-RECORD.
          05 CUST-ID PIC 9(8).
          05 CUST-NAME PIC X(30).
          05 CUST-BALANCE PIC S9(9)V99.
""")

        result = analyze_cobol(tmp_path)

        # Should find data items in copybook
        data_items = [s for s in result.symbols if s.kind == "data"]
        names = [d.name for d in data_items]
        assert "CUSTOMER-RECORD" in names or "CUST-ID" in names

    def test_handles_multiple_files(self, tmp_path: Path) -> None:
        """Should analyze multiple COBOL files."""
        (tmp_path / "main.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAIN-PROG.
       PROCEDURE DIVISION.
           STOP RUN.
""")
        (tmp_path / "util.cbl").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. UTIL-PROG.
       PROCEDURE DIVISION.
           STOP RUN.
""")

        result = analyze_cobol(tmp_path)

        programs = [s for s in result.symbols if s.kind == "program"]
        names = [p.name for p in programs]
        assert "MAIN-PROG" in names
        assert "UTIL-PROG" in names

    def test_cross_file_call_resolution(self, tmp_path: Path) -> None:
        """Should resolve CALL to programs defined in other files."""
        # Define a called program
        (tmp_path / "subprog.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SUB-PROG.
       PROCEDURE DIVISION.
           DISPLAY "SUBPROGRAM".
           STOP RUN.
""")
        # Define caller that CALLs the subprogram
        (tmp_path / "caller.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. CALLER-PROG.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL "SUB-PROG".
           STOP RUN.
""")

        result = analyze_cobol(tmp_path)

        call_edges = [e for e in result.edges if e.meta.get("call_type") == "call"]
        assert len(call_edges) >= 1
        # Should resolve to actual symbol, not external
        sub_prog_call = next(e for e in call_edges if "SUB-PROG" in e.dst)
        assert "external" not in sub_prog_call.dst
        assert sub_prog_call.confidence > 0.70  # Resolved has higher confidence

    def test_empty_repo_returns_empty_result(self, tmp_path: Path) -> None:
        """Should return empty result for repo with no COBOL files."""
        (tmp_path / "readme.txt").write_text("Not COBOL")

        result = analyze_cobol(tmp_path)

        assert result.symbols == []
        assert result.edges == []


class TestAnalyzeCOBOLFallback:
    """Tests for fallback when COBOL tree-sitter is not available."""

    def test_returns_skipped_when_unavailable(self, tmp_path: Path) -> None:
        """Should return skipped result when tree-sitter not available."""
        (tmp_path / "test.cob").write_text("IDENTIFICATION DIVISION.")

        import hypergumbo_lang_extended1.cobol as cobol_mod

        with patch.object(cobol_mod._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="cobol analysis skipped"):
                result = analyze_cobol(tmp_path)
        assert result.skipped
        assert "not available" in result.skip_reason


class TestCobolCallerAndTargetByPosition:
    """INV-lutaj / WI-kosar: a PERFORM binds the paragraph or section of that
    name in the performing program; a statement's src is the paragraph or
    section header that precedes it, found by position."""

    @staticmethod
    def _perform_pairs(result):
        by_id = {s.id: s for s in result.symbols}
        return [
            (by_id[e.src], by_id[e.dst])
            for e in result.edges if e.meta.get("call_type") == "perform"
        ]

    def test_perform_binds_this_files_paragraph_over_another_files(self, tmp_path: Path) -> None:
        for name, prog in (("a.cbl", "A-PROG"), ("b.cbl", "B-PROG")):
            (tmp_path / name).write_text(f"""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. {prog}.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM INIT-PARA.
           STOP RUN.
       INIT-PARA.
           DISPLAY "{prog}".
""")

        result = analyze_cobol(tmp_path)

        pairs = self._perform_pairs(result)
        assert len(pairs) == 2
        for src, dst in pairs:
            assert (src.name, dst.name) == ("MAIN-PARA", "INIT-PARA")
            assert src.path == dst.path, (src.path, dst.path)

    def test_section_header_updates_the_caller(self, tmp_path: Path) -> None:
        (tmp_path / "sec.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SEC-TEST.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM WORK-SEC.
           STOP RUN.
       WORK-SEC SECTION.
           PERFORM INIT-PARA.
       INIT-PARA.
           DISPLAY "INIT".
""")

        result = analyze_cobol(tmp_path)

        pairs = {
            (src.kind, src.name, dst.kind, dst.name)
            for src, dst in self._perform_pairs(result)
        }
        assert pairs == {
            ("paragraph", "MAIN-PARA", "section", "WORK-SEC"),
            ("section", "WORK-SEC", "paragraph", "INIT-PARA"),
        }

    def test_two_programs_in_one_file_keep_their_own_perform_targets(self, tmp_path: Path) -> None:
        (tmp_path / "two.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. FIRST-PROG.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM INIT-PARA.
           STOP RUN.
       INIT-PARA.
           DISPLAY "FIRST".
       END PROGRAM FIRST-PROG.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECOND-PROG.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM INIT-PARA.
           STOP RUN.
       INIT-PARA.
           DISPLAY "SECOND".
       END PROGRAM SECOND-PROG.
""")

        result = analyze_cobol(tmp_path)

        pairs = self._perform_pairs(result)
        assert len(pairs) == 2
        assert len({src.id for src, _ in pairs}) == 2, "each program's MAIN-PARA is its own caller"
        for src, dst in pairs:
            # INIT-PARA is three lines below its own program's MAIN-PARA; the
            # other program's is nine lines away.
            assert dst.span.start_line - src.span.start_line == 3, (src.span, dst.span)


class TestCobolResolvedBy:
    """``meta["resolved_by"]`` per route of ``_resolve_target`` (audit 0030)."""

    def test_program_file_and_run_routes(self, tmp_path: Path) -> None:
        (tmp_path / "main.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAIN-PROG.
       PROCEDURE DIVISION.
       MAIN-PARA.
           PERFORM INIT-PARA.
           CALL 'HELPER-PROG'.
           CALL 'OTHER-PROG'.
           STOP RUN.
       INIT-PARA.
           DISPLAY "INIT".
       END PROGRAM MAIN-PROG.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. HELPER-PROG.
       PROCEDURE DIVISION.
       H-PARA.
           DISPLAY "H".
       END PROGRAM HELPER-PROG.
""")
        (tmp_path / "other.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. OTHER-PROG.
       PROCEDURE DIVISION.
       O-PARA.
           DISPLAY "O".
""")
        result = analyze_cobol(tmp_path)
        by_id = {s.id: s for s in result.symbols}
        marks = {
            by_id[e.dst].name: {**(e.meta or {}), "resolved_by": e.resolved_by} for e in result.edges
            if e.edge_type == "calls" and e.dst in by_id
        }
        # A paragraph of the performing program.
        assert marks["INIT-PARA"] == {
            "file": "main.cob", "call_type": "perform", "resolved_by": "same_module",
        }
        # Another program of the same file.
        assert marks["HELPER-PROG"] == {
            "file": "main.cob", "call_type": "call", "resolved_by": "same_file",
        }
        # A program of another file, through the run-wide resolver.
        assert marks["OTHER-PROG"] == {
            "file": "main.cob", "call_type": "call", "resolved_by": "name",
        }

    def test_unresolved_call_keeps_its_meta(self, tmp_path: Path) -> None:
        (tmp_path / "main.cob").write_text("""
       IDENTIFICATION DIVISION.
       PROGRAM-ID. MAIN-PROG.
       PROCEDURE DIVISION.
       MAIN-PARA.
           CALL 'NOWHERE'.
           STOP RUN.
""")
        result = analyze_cobol(tmp_path)
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert len(calls) == 1
        assert calls[0].meta == {"file": "main.cob", "call_type": "call"}
