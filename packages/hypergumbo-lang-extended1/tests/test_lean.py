# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Lean analyzer.

Lean analysis uses tree-sitter to extract:
- Symbols: def, theorem, lemma, structure, inductive, class, instance
- Edges: imports

Lean 4 is an interactive theorem prover and programming language.
Unlike typical programming languages, "calls" are less meaningful than
"references" (dependencies between theorems/lemmas).

Test coverage includes:
- Definition detection (def, abbrev)
- Theorem/lemma detection
- Structure detection
- Inductive type detection
- Class/instance detection
- Import statements
- Two-pass cross-file resolution

Note: tree-sitter-lean is built from source via scripts/build-source-grammars.
CI builds this grammar automatically.
"""
from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_lang_extended1.lean import analyze_lean, is_lean_tree_sitter_available


def make_lean_file(tmp_path: Path, name: str, content: str) -> Path:
    """Create a Lean file with given content."""
    file_path = tmp_path / name
    file_path.write_text(content)
    return file_path


class TestLeanAnalyzerAvailability:
    """Tests for tree-sitter-lean availability detection."""

    def test_is_lean_tree_sitter_available(self) -> None:
        """Check if tree-sitter-lean is detected (should be installed)."""
        assert is_lean_tree_sitter_available() is True


class TestLeanDefinitionDetection:
    """Tests for Lean definition symbol extraction."""

    def test_detect_def(self, tmp_path: Path) -> None:
        """Detect def declaration."""
        make_lean_file(tmp_path, "Example.lean", """
def double (n : Nat) : Nat := n + n
""")

        result = analyze_lean(tmp_path)

        assert not result.skipped
        symbols = result.symbols
        func = next((s for s in symbols if s.name == "double"), None)
        assert func is not None
        assert func.kind == "function"
        assert func.language == "lean"


class TestLeanTheoremDetection:
    """Tests for Lean theorem/lemma symbol extraction."""

    def test_detect_theorem(self, tmp_path: Path) -> None:
        """Detect theorem declaration."""
        make_lean_file(tmp_path, "Example.lean", """
theorem add_comm (a b : Nat) : a + b = b + a := Nat.add_comm a b
""")

        result = analyze_lean(tmp_path)

        symbols = result.symbols
        thm = next((s for s in symbols if s.name == "add_comm"), None)
        assert thm is not None
        assert thm.kind == "theorem"
        assert thm.language == "lean"


class TestLeanStructureDetection:
    """Tests for Lean structure detection."""

    def test_detect_structure(self, tmp_path: Path) -> None:
        """Detect structure declaration."""
        make_lean_file(tmp_path, "Example.lean", """
structure Person where
  name : String
  age : Nat
""")

        result = analyze_lean(tmp_path)

        symbols = result.symbols
        struct = next((s for s in symbols if s.name == "Person"), None)
        assert struct is not None
        # WI-zipis / audit-0015: Lean `structure` folds to canonical `struct`.
        assert struct.kind == "struct"
        assert struct.language == "lean"


class TestLeanInductiveDetection:
    """Tests for Lean inductive type detection."""

    def test_detect_inductive(self, tmp_path: Path) -> None:
        """Detect inductive type declaration."""
        make_lean_file(tmp_path, "Example.lean", """
inductive MyList (A : Type) where
  | nil : MyList A
  | cons : A -> MyList A -> MyList A
""")

        result = analyze_lean(tmp_path)

        symbols = result.symbols
        ind = next((s for s in symbols if s.name == "MyList"), None)
        assert ind is not None
        assert ind.kind == "inductive"
        assert ind.language == "lean"


class TestLeanImportDetection:
    """Tests for Lean import edge extraction."""

    def test_detect_import(self, tmp_path: Path) -> None:
        """Detect import statement."""
        make_lean_file(tmp_path, "Example.lean", """
import Mathlib.Data.Nat.Basic

def foo := 42
""")

        result = analyze_lean(tmp_path)

        edges = result.edges
        import_edges = [e for e in edges if e.edge_type == "imports"]
        assert len(import_edges) >= 1

        # Check import target
        targets = [e.dst for e in import_edges]
        assert any("Mathlib" in t for t in targets)

    def test_intra_repo_import_resolves_to_file_id(self, tmp_path: Path) -> None:
        """Import of an in-repo module resolves to the file node ID.

        When file A imports module Foo.Bar and Foo/Bar.lean exists in the
        repo, the import edge dst should use the file ID format
        (lean:Foo/Bar.lean:1-1:file:file), NOT the module format
        (lean:Foo.Bar:0-0:module:module): no node carries the module ID, so
        the edge would dangle and the intra-repo import would be unreachable.
        """
        # Create two files: Lib/Utils.lean and Main.lean importing it
        (tmp_path / "Lib").mkdir()
        make_lean_file(tmp_path, "Lib/Utils.lean", """
def helper := 42
""")
        make_lean_file(tmp_path, "Main.lean", """
import Lib.Utils

def main := helper
""")

        result = analyze_lean(tmp_path)

        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        # Should have at least one import edge from Main.lean → Lib/Utils.lean
        assert len(import_edges) >= 1

        main_imports = [e for e in import_edges
                        if "Main.lean" in e.src]
        assert len(main_imports) == 1, (
            f"Expected 1 import from Main.lean, got {len(main_imports)}: "
            f"{[e.dst for e in main_imports]}"
        )
        edge = main_imports[0]
        # Must resolve to file ID, not module ID
        assert edge.dst == "lean:Lib/Utils.lean:1-1:file:file", (
            f"Expected file ID 'lean:Lib/Utils.lean:1-1:file:file', "
            f"got '{edge.dst}'"
        )

    def test_external_import_keeps_module_id(self, tmp_path: Path) -> None:
        """Import of an external module keeps the module ID format.

        When the imported module doesn't correspond to a file in the repo
        (e.g., Mathlib.Data.Nat.Basic), the edge dst should stay as a
        module ID (lean:Mathlib.Data.Nat.Basic:0-0:module:module).
        """
        make_lean_file(tmp_path, "Example.lean", """
import Mathlib.Data.Nat.Basic

def foo := 42
""")

        result = analyze_lean(tmp_path)

        import_edges = [e for e in result.edges if e.edge_type == "imports"]
        assert len(import_edges) >= 1
        edge = import_edges[0]
        # External import: keeps module ID format
        assert edge.dst == "lean:Mathlib.Data.Nat.Basic:0-0:module:module", (
            f"Expected module ID for external import, got '{edge.dst}'"
        )


class TestLeanAnalyzerWhenUnavailable:
    """Tests for graceful handling when tree-sitter-lean unavailable."""

    def test_returns_empty_when_no_lean_files(self, tmp_path: Path) -> None:
        """Returns empty result when no Lean files present."""
        # Create a non-Lean file
        (tmp_path / "test.py").write_text("print('hello')")

        result = analyze_lean(tmp_path)

        # Should return empty but not skipped
        assert len(result.symbols) == 0
        assert len(result.edges) == 0

    def test_analyze_lean_returns_skipped_when_unavailable(self, tmp_path: Path) -> None:
        """Analyzer returns skipped result when tree-sitter-lean not available."""
        from hypergumbo_lang_extended1 import lean as lean_module

        # Create a Lean file
        make_lean_file(tmp_path, "Example.lean", "def foo := 42")

        with patch.object(lean_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="lean analysis skipped"):
                result = lean_module.analyze_lean(tmp_path)

        assert result.skipped is True
        assert "lean" in result.skip_reason
        assert len(result.symbols) == 0
        assert len(result.edges) == 0


class TestLeanSignatureExtraction:
    """Tests for Lean function signature extraction."""

    def test_def_signature(self, tmp_path: Path) -> None:
        """Extract signature from def with parameters and return type."""
        make_lean_file(tmp_path, "Example.lean", """
def double (n : Nat) : Nat := n + n
""")
        result = analyze_lean(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "double"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(n : Nat) : Nat"

    def test_theorem_signature(self, tmp_path: Path) -> None:
        """Extract signature from theorem with parameters and proof type."""
        make_lean_file(tmp_path, "Example.lean", """
theorem add_comm (a b : Nat) : a + b = b + a := Nat.add_comm a b
""")
        result = analyze_lean(tmp_path)
        thms = [s for s in result.symbols if s.kind == "theorem" and s.name == "add_comm"]
        assert len(thms) == 1
        assert thms[0].signature == "(a b : Nat) : a + b = b + a"

    def test_def_no_params(self, tmp_path: Path) -> None:
        """Extract signature from def without parameters."""
        make_lean_file(tmp_path, "Example.lean", """
def answer : Nat := 42
""")
        result = analyze_lean(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "answer"]
        assert len(funcs) == 1
        assert funcs[0].signature == ": Nat"


class TestLeanReferenceEdges:
    """Tests for reference edge extraction in Lean."""

    def test_def_references(self, tmp_path: Path) -> None:
        """Def bodies create reference edges to used symbols."""
        make_lean_file(tmp_path, "Example.lean", """\
def double (n : Nat) : Nat :=
  n + n

def quadruple (n : Nat) : Nat :=
  double (double n)
""")
        result = analyze_lean(tmp_path)
        ref_edges = [e for e in result.edges if e.edge_type == "references"]
        double_sym = next(s for s in result.symbols if s.name == "double")
        quad_sym = next(s for s in result.symbols if s.name == "quadruple")
        # quadruple → double reference
        assert any(
            e.src == quad_sym.id and e.dst == double_sym.id
            for e in ref_edges
        ), f"Expected quadruple→double reference, got: {[(e.src, e.dst) for e in ref_edges]}"

    def test_cross_file_reference(self, tmp_path: Path) -> None:
        """References across files are resolved."""
        make_lean_file(tmp_path, "Lib.lean", """\
def helper (n : Nat) : Nat :=
  n + 1
""")
        make_lean_file(tmp_path, "Main.lean", """\
import Lib

def caller (x : Nat) : Nat :=
  helper x
""")
        result = analyze_lean(tmp_path)
        ref_edges = [e for e in result.edges if e.edge_type == "references"]
        # Should have at least one reference edge
        assert len(ref_edges) >= 1

    def test_type_signature_references(self, tmp_path: Path) -> None:
        """Type signatures create reference edges (WI-juviz)."""
        make_lean_file(tmp_path, "Types.lean", """\
structure MyNat where
  val : Nat

def mkNat (n : Nat) : MyNat :=
  { val := n }

theorem natId (x : MyNat) : MyNat :=
  x
""")
        result = analyze_lean(tmp_path)
        ref_edges = [e for e in result.edges if e.edge_type == "references"]
        my_nat_sym = next(
            (s for s in result.symbols if s.name == "MyNat"), None
        )
        assert my_nat_sym is not None, "MyNat structure should be detected"
        # mkNat and natId both reference MyNat in their type signatures
        refs_to_mynat = [e for e in ref_edges if e.dst == my_nat_sym.id]
        assert len(refs_to_mynat) >= 2, (
            f"Expected >= 2 references to MyNat from type signatures, "
            f"got {len(refs_to_mynat)}: {[(e.src, e.dst) for e in refs_to_mynat]}"
        )

    def test_instance_creates_outgoing_references(self, tmp_path: Path) -> None:
        """Instance declarations create outgoing reference edges.

        Lean instance declarations like `instance myAdd : Add Nat` reference
        symbols in their body. Without scanning instance nodes for references,
        instance symbols become orphans.
        """
        make_lean_file(tmp_path, "Example.lean", """\
def double (n : Nat) : Nat :=
  n + n

instance myAdd : Add Nat where
  add a b := double a
""")
        result = analyze_lean(tmp_path)
        ref_edges = [e for e in result.edges if e.edge_type == "references"]
        instance_syms = [s for s in result.symbols if s.kind == "instance"]
        double_sym = next(
            (s for s in result.symbols if s.name == "double"), None
        )
        assert double_sym is not None
        # The instance should exist and have outgoing reference to double
        assert len(instance_syms) >= 1, "Should detect instance symbol"
        instance_ids = {s.id for s in instance_syms}
        instance_refs = [
            e for e in ref_edges if e.src in instance_ids
        ]
        assert len(instance_refs) >= 1, (
            f"Instance should have outgoing references (e.g., to 'double'), "
            f"got {len(instance_refs)} from instance IDs {instance_ids}"
        )

    def test_unnamed_instance_detected(self, tmp_path: Path) -> None:
        """Unnamed instances (instance : Typeclass Type) are detected.

        Lean allows unnamed instances where the compiler generates a name.
        These should still be detected as symbols using the typeclass name.
        """
        make_lean_file(tmp_path, "Example.lean", """\
instance : Add Nat where
  add a b := a
""")
        result = analyze_lean(tmp_path)
        instance_syms = [s for s in result.symbols if s.kind == "instance"]
        assert len(instance_syms) >= 1, (
            f"Unnamed instance should be detected, got: "
            f"{[s.kind + ':' + s.name for s in result.symbols]}"
        )

    def test_structure_creates_outgoing_references(self, tmp_path: Path) -> None:
        """Structure declarations create outgoing reference edges.

        When a structure's field types reference other defined symbols,
        the structure symbol should have outgoing reference edges.
        Without scanning structure nodes, structure symbols become orphans.
        """
        make_lean_file(tmp_path, "Example.lean", """\
structure Config where
  name : String
  value : Nat

structure AppState where
  config : Config
  count : Nat
""")
        result = analyze_lean(tmp_path)
        ref_edges = [e for e in result.edges if e.edge_type == "references"]
        config_sym = next(
            (s for s in result.symbols if s.name == "Config"), None
        )
        appstate_sym = next(
            (s for s in result.symbols if s.name == "AppState"), None
        )
        assert config_sym is not None
        assert appstate_sym is not None
        # AppState should reference Config via its field type
        appstate_refs = [
            e for e in ref_edges
            if e.src == appstate_sym.id and e.dst == config_sym.id
        ]
        assert len(appstate_refs) >= 1, (
            f"AppState should reference Config, "
            f"got refs from AppState: {[(e.src, e.dst) for e in ref_edges if e.src == appstate_sym.id]}"
        )

    def test_cross_file_ref_requires_import(self, tmp_path: Path) -> None:
        """References to symbols in non-imported files are suppressed.

        When file A defines ``pSpec`` and file B uses the identifier ``pSpec``
        without importing A, no reference edge should be created. This
        prevents massive false-positive cross-file edges from name collisions
        with same-named local variables in unrelated files.
        """
        (tmp_path / "Lib").mkdir()
        make_lean_file(tmp_path, "Lib/Defs.lean", """\
def pSpec := 42
""")
        # File that uses `pSpec` but does NOT import Lib.Defs
        make_lean_file(tmp_path, "Other.lean", """\
def caller := pSpec
""")
        # File that uses `pSpec` AND imports Lib.Defs
        make_lean_file(tmp_path, "Good.lean", """\
import Lib.Defs

def user := pSpec
""")

        result = analyze_lean(tmp_path)
        ref_edges = [e for e in result.edges if e.edge_type == "references"]
        pspec_sym = next(
            (s for s in result.symbols if s.name == "pSpec"), None
        )
        assert pspec_sym is not None, "pSpec should be detected"

        # Other.lean → pSpec: should NOT have a reference edge (no import)
        other_refs = [
            e for e in ref_edges
            if e.dst == pspec_sym.id and "Other.lean" in e.src
        ]
        assert len(other_refs) == 0, (
            f"Other.lean should NOT reference pSpec (no import), "
            f"but got {len(other_refs)} edges"
        )

        # Good.lean → pSpec: SHOULD have a reference edge (imports Lib.Defs)
        good_refs = [
            e for e in ref_edges
            if e.dst == pspec_sym.id and "Good.lean" in e.src
        ]
        assert len(good_refs) >= 1, (
            f"Good.lean should reference pSpec (imports Lib.Defs), "
            f"but got {len(good_refs)} edges"
        )


class TestLeanCyclomaticComplexity:
    """INV-loguk: callable lean symbols carry non-null CC + LOC.
    Real-grammar verification (if_then_else/match_alt + &&/||)."""

    def test_branchy_callables_have_expected_cc(self, tmp_path) -> None:
        from hypergumbo_lang_extended1.lean import analyze_lean
        (tmp_path / 'T.lean').write_text('def classify (n : Nat) : String :=\n  if n == 0 then\n    "zero"\n  else if n == 1 then\n    "one"\n  else if n > 100 && n < 200 then\n    "big"\n  else\n    "other"\n\ndef describe (n : Nat) : String :=\n  match n with\n  | 0 => "none"\n  | 1 => "single"\n  | _ => "many"\n')
        result = analyze_lean(tmp_path)
        assert not result.skipped
        by = {s.name: s for s in result.symbols if s.kind in ('function', 'theorem')}
        assert by['classify'].cyclomatic_complexity == 5, by['classify'].cyclomatic_complexity
        assert by['classify'].line_span is not None
        assert by['describe'].cyclomatic_complexity == 4, by['describe'].cyclomatic_complexity
        assert by['describe'].line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path) -> None:
        from hypergumbo_lang_extended1.lean import analyze_lean
        (tmp_path / 'T.lean').write_text('def classify (n : Nat) : String :=\n  if n == 0 then\n    "zero"\n  else if n == 1 then\n    "one"\n  else if n > 100 && n < 200 then\n    "big"\n  else\n    "other"\n\ndef describe (n : Nat) : String :=\n  match n with\n  | 0 => "none"\n  | 1 => "single"\n  | _ => "many"\n')
        result = analyze_lean(tmp_path)
        callables = [s for s in result.symbols if s.kind in ('function', 'theorem')]
        assert callables
        for s in callables:
            assert s.cyclomatic_complexity is not None, (s.kind, s.name)
            assert s.line_span is not None, (s.kind, s.name)
        for s in result.symbols:
            if s.kind not in ('function', 'theorem'):
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


class TestLeanShapeId:
    """A def, abbrev or theorem carries the shape of its whole declaration,
    body included; other kinds carry none (WI-gifak)."""

    def test_definitions_and_theorems_carry_a_body_shape(self, tmp_path: Path) -> None:
        make_lean_file(tmp_path, "S.lean", """def one (a : Nat) : Nat :=
  if a > 1 then 1 else 2

def two (b : Nat) : Nat :=
  if b > 3 then 3 else 4

def three (c : Nat) : Nat :=
  c + 1

def four : Nat -> Nat
  | 0 => 1
  | _ => 2

def five : Nat -> Nat
  | 0 => 3
  | _ => 4

theorem t (n : Nat) : n + 0 = n := by
  simp

structure P where
  x : Nat

instance : Add Nat where
  add := Nat.add
""")
        result = analyze_lean(tmp_path)
        by_name = {s.name: s for s in result.symbols}
        # Reach.
        assert {"one", "two", "three", "four", "five", "t", "P", "Add"} <= set(by_name)
        assert by_name["one"].shape_id and by_name["one"].shape_id == by_name["two"].shape_id
        assert by_name["three"].shape_id and by_name["three"].shape_id != by_name["one"].shape_id
        # A definition by pattern matching: its equations are its body.
        assert by_name["four"].shape_id and by_name["four"].shape_id == by_name["five"].shape_id
        assert by_name["four"].shape_id != by_name["one"].shape_id
        assert by_name["t"].kind == "theorem" and by_name["t"].shape_id
        # Kinds repeat-finder does not compare carry none.
        assert by_name["P"].shape_id is None
        assert by_name["Add"].shape_id is None

    def test_a_declaration_with_no_body_has_no_shape_source(self) -> None:
        """The grammar gives no def without a body or equations (a missing
        ``:=`` is a parse error), so the bodyless branch is reached here with
        a node that has neither: a ``structure``."""
        from hypergumbo_lang_extended1.lean import LeanAnalyzer, _shape_source

        tree = LeanAnalyzer()._create_parser().parse(b"structure P where\n  x : Nat\n")
        structure = tree.root_node.children[0].children[0]
        assert structure.type == "structure"  # reach
        assert _shape_source(structure) is None
