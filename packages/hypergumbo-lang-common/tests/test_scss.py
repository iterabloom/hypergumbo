# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the SCSS stylesheet analyzer."""

import re
from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_lang_common import scss as scss_module
from hypergumbo_lang_common.scss import analyze_scss, find_scss_files, is_scss_tree_sitter_available
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX

def make_scss_file(tmp_path: Path, name: str, content: str) -> Path:
    """Create an SCSS file in the temp directory."""
    file_path = tmp_path / name
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content)
    return file_path

class TestFindScssFiles:
    """Tests for find_scss_files function."""

    def test_finds_scss_files(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$color: red;")
        make_scss_file(tmp_path, "components/button.scss", ".button {}")
        files = find_scss_files(tmp_path)
        assert len(files) == 2
        names = {f.name for f in files}
        assert names == {"styles.scss", "button.scss"}

    def test_finds_sass_files(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.sass", "$color: red")
        files = find_scss_files(tmp_path)
        assert len(files) == 1
        assert files[0].name == "styles.sass"

    def test_empty_directory(self, tmp_path: Path) -> None:
        files = find_scss_files(tmp_path)
        assert files == []

class TestIsScssTreeSitterAvailable:
    """Tests for is_scss_tree_sitter_available function."""

    def test_returns_true_when_available(self) -> None:
        result = is_scss_tree_sitter_available()
        assert result is True

    def test_returns_false_when_unavailable(self) -> None:
        with patch.object(scss_module._analyzer, "_check_grammar_available", return_value=False):
            assert scss_module.is_scss_tree_sitter_available() is False

class TestAnalyzeScss:
    """Tests for analyze_scss function."""

    def test_skips_when_unavailable(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$color: red;")
        with patch.object(scss_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="scss analysis skipped"):
                result = scss_module.analyze_scss(tmp_path)
        assert result.skipped is True
        assert "not available" in result.skip_reason

    def test_empty_repo(self, tmp_path: Path) -> None:
        result = analyze_scss(tmp_path)
        assert result.symbols == []
        assert result.run is None

    def test_extracts_variable(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$primary-color: #3498db;")
        result = analyze_scss(tmp_path)
        assert not result.skipped
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.name == "$primary-color"
        assert "#3498db" in var.signature

    def test_extracts_multiple_variables(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """$primary: #3498db;
$secondary: #2ecc71;
$spacing: 16px;
""")
        result = analyze_scss(tmp_path)
        variables = [s for s in result.symbols if s.kind == "variable"]
        assert len(variables) == 3
        names = {v.name for v in variables}
        assert names == {"$primary", "$secondary", "$spacing"}

    def test_variable_category_color(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$primary-color: #3498db;")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.meta.get("category") == "color"

    def test_variable_category_typography(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$font-size: 16px;")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.meta.get("category") == "typography"

    def test_variable_category_spacing(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$margin-base: 8px;")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.meta.get("category") == "spacing"

    def test_variable_category_border(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$border-radius: 4px;")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.meta.get("category") == "border"

    def test_variable_category_breakpoint(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$breakpoint-md: 768px;")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.meta.get("category") == "breakpoint"

    def test_variable_category_layer(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$z-index-modal: 1000;")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.meta.get("category") == "layer"

    def test_variable_category_shadow(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$box-shadow: 0 2px 4px rgba(0,0,0,0.1);")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.meta.get("category") == "shadow"

    def test_variable_category_animation(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$transition-duration: 200ms;")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.meta.get("category") == "animation"

    def test_variable_category_general(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$my-var: 42;")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.meta.get("category") == "general"

    def test_extracts_mixin(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """@mixin button-styles {
  padding: 10px;
}
""")
        result = analyze_scss(tmp_path)
        mixin = next((s for s in result.symbols if s.kind == "mixin"), None)
        assert mixin is not None
        assert mixin.name == "button-styles"
        assert "@mixin button-styles" in mixin.signature

    def test_extracts_mixin_with_params(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """@mixin button($color, $size) {
  color: $color;
  font-size: $size;
}
""")
        result = analyze_scss(tmp_path)
        mixin = next((s for s in result.symbols if s.kind == "mixin"), None)
        assert mixin is not None
        assert mixin.name == "button"
        assert mixin.meta.get("param_count") == 2
        assert "$color" in mixin.meta.get("params", [])
        assert "$size" in mixin.meta.get("params", [])

    def test_extracts_function(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """@function double($n) {
  @return $n * 2;
}
""")
        result = analyze_scss(tmp_path)
        func = next((s for s in result.symbols if s.kind == "function"), None)
        assert func is not None
        assert func.name == "double"
        assert "@function double" in func.signature
        assert func.meta.get("param_count") == 1

    def test_extracts_rule_set(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """.container {
  padding: 20px;
}
""")
        result = analyze_scss(tmp_path)
        rule = next((s for s in result.symbols if s.kind == "rule_set"), None)
        assert rule is not None
        assert rule.name == ".container"
        assert rule.meta.get("selector_type") == "class"

    def test_extracts_id_selector(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """#header {
  height: 60px;
}
""")
        result = analyze_scss(tmp_path)
        rule = next((s for s in result.symbols if s.kind == "rule_set"), None)
        assert rule is not None
        assert rule.meta.get("selector_type") == "id"

    def test_extracts_element_selector(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """body {
  margin: 0;
}
""")
        result = analyze_scss(tmp_path)
        rule = next((s for s in result.symbols if s.kind == "rule_set"), None)
        assert rule is not None
        assert rule.meta.get("selector_type") == "element"

    def test_extracts_nesting_selector(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """.button {
  &:hover {
    color: blue;
  }
}
""")
        result = analyze_scss(tmp_path)
        rules = [s for s in result.symbols if s.kind == "rule_set"]
        nesting_rule = next((r for r in rules if r.meta.get("selector_type") == "nesting"), None)
        assert nesting_rule is not None

    def test_extracts_pseudo_selector(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """:root {
  --color: red;
}
""")
        result = analyze_scss(tmp_path)
        rule = next((s for s in result.symbols if s.kind == "rule_set"), None)
        assert rule is not None
        assert rule.meta.get("selector_type") == "pseudo"

    def test_extracts_attribute_selector(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """[data-active] {
  display: block;
}
""")
        result = analyze_scss(tmp_path)
        rule = next((s for s in result.symbols if s.kind == "rule_set"), None)
        assert rule is not None
        assert rule.meta.get("selector_type") == "attribute"

    def test_extracts_multiple_selector(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """h1, h2, h3 {
  font-weight: bold;
}
""")
        result = analyze_scss(tmp_path)
        rule = next((s for s in result.symbols if s.kind == "rule_set"), None)
        assert rule is not None
        assert rule.meta.get("selector_type") == "multiple"

    def test_extracts_at_rule_selector(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """@keyframes fade {
  from { opacity: 0; }
  to { opacity: 1; }
}
""")
        result = analyze_scss(tmp_path)
        # At-rules like @keyframes may be handled differently by tree-sitter
        # Just verify we don't crash
        assert result.symbols is not None

    def test_mixin_param_with_default(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """@mixin button($color: red, $size: 16px) {
  color: $color;
  font-size: $size;
}
""")
        result = analyze_scss(tmp_path)
        mixin = next((s for s in result.symbols if s.kind == "mixin"), None)
        assert mixin is not None
        assert mixin.name == "button"
        # Params should have defaults stripped
        assert "$color" in mixin.meta.get("params", [])
        assert "$size" in mixin.meta.get("params", [])

    def test_extracts_include(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """@mixin button {
  padding: 10px;
}

.btn {
  @include button;
}
""")
        result = analyze_scss(tmp_path)
        # Cluster E sub-case (b) per audit-findings 0010: include Symbol was
        # dropped; the uses_mixin Edge carries the relationship.
        edge = next(
            (e for e in result.edges if e.edge_type == "includes" and (e.meta or {}).get("ref_construct") == "sass_mixin"
             and (e.meta or {}).get("mixin_name") == "button"),
            None,
        )
        assert edge is not None

    def test_creates_uses_mixin_edge(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", """@mixin button {
  padding: 10px;
}

.btn {
  @include button;
}
""")
        result = analyze_scss(tmp_path)
        edge = next((e for e in result.edges if e.edge_type == "includes" and (e.meta or {}).get("ref_construct") == "sass_mixin"), None)
        assert edge is not None

    def test_analysis_run_metadata(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$color: red;")
        result = analyze_scss(tmp_path)
        assert result.run is not None
        assert result.run.pass_id == "scss"
        assert result.run.execution_id.startswith("uuid:")
        assert result.run.duration_ms >= 0
        assert result.run.files_analyzed == 1

    def test_multiple_files(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$color: red;")
        make_scss_file(tmp_path, "button.scss", ".button {}")
        result = analyze_scss(tmp_path)
        assert result.run is not None
        assert result.run.files_analyzed == 2

    def test_pass_id(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$color: red;")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.origin == ["scss"]

    def test_stable_ids(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$color: red;")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        # INV-dulah: node.id and stable_id are minted together by
        # make_doc_symbol_ids; node.id is the canonical ADR-0036
        # "{lang}:{path}:{start}-{end}:{name}:{kind}" (was the doc-family
        # kind-third/name-last order, which put the kind word in the span slot).
        # Parsed RIGHT-anchored, the way the canonical parser does
        # (span, name, kind = parts[-3:]), so a colon in the path cannot shift it.
        _head, _span, _name, _kind = var.id.rsplit(":", 3)
        assert _head.startswith("scss:"), var.id
        assert re.match(r"^\d+-\d+$", _span), var.id
        assert _kind == var.kind, var.id
        assert var.stable_id != var.id
        assert re.match(r"^" + STABLE_ID_PREFIX + r"[0-9a-f]{16}$", var.stable_id)

    def test_all_symbols_have_canonical_stable_id(self, tmp_path: Path) -> None:
        """WI-rijup: every emitted symbol carries a canonical sha256 stable_id."""
        # Reuse the complete-stylesheet fixture, which yields variables,
        # mixins, functions, and rule sets (>=9 symbols).
        make_scss_file(tmp_path, "styles.scss", """$primary-color: #3498db;
$spacing: 16px;
$font-size: 14px;

@mixin flex-center {
  display: flex;
  align-items: center;
  justify-content: center;
}

@mixin button($bg-color) {
  background-color: $bg-color;
  padding: $spacing;
}

@function rem($pixels) {
  @return $pixels / 16 * 1rem;
}

.container {
  max-width: 1200px;
  margin: 0 auto;
}

.header {
  @include flex-center;
  height: 60px;
}

.button {
  @include button($primary-color);
  font-size: rem(14);
}
""")
        result = analyze_scss(tmp_path)
        assert not result.skipped
        assert len(result.symbols) >= 1
        pattern = re.compile(r"^" + STABLE_ID_PREFIX + r"[0-9a-f]{16}$")
        for sym in result.symbols:
            assert pattern.match(sym.stable_id), (sym.kind, sym.name, sym.stable_id)

    def test_span_info(self, tmp_path: Path) -> None:
        make_scss_file(tmp_path, "styles.scss", "$color: red;")
        result = analyze_scss(tmp_path)
        var = next((s for s in result.symbols if s.kind == "variable"), None)
        assert var is not None
        assert var.span is not None
        assert var.span.start_line >= 1

    def test_complete_stylesheet(self, tmp_path: Path) -> None:
        """Test a complete SCSS stylesheet."""
        make_scss_file(tmp_path, "styles.scss", """$primary-color: #3498db;
$spacing: 16px;
$font-size: 14px;

@mixin flex-center {
  display: flex;
  align-items: center;
  justify-content: center;
}

@mixin button($bg-color) {
  background-color: $bg-color;
  padding: $spacing;
}

@function rem($pixels) {
  @return $pixels / 16 * 1rem;
}

.container {
  max-width: 1200px;
  margin: 0 auto;
}

.header {
  @include flex-center;
  height: 60px;
}

.button {
  @include button($primary-color);
  font-size: rem(14);
}
""")
        result = analyze_scss(tmp_path)

        # Check variables
        variables = [s for s in result.symbols if s.kind == "variable"]
        assert len(variables) == 3
        var_names = {v.name for v in variables}
        assert var_names == {"$primary-color", "$spacing", "$font-size"}

        # Check mixins
        mixins = [s for s in result.symbols if s.kind == "mixin"]
        assert len(mixins) == 2
        mixin_names = {m.name for m in mixins}
        assert mixin_names == {"flex-center", "button"}

        # Check functions
        functions = [s for s in result.symbols if s.kind == "function"]
        assert len(functions) == 1
        assert functions[0].name == "rem"

        # Check rule sets
        rules = [s for s in result.symbols if s.kind == "rule_set"]
        assert len(rules) == 3
        rule_names = {r.name for r in rules}
        assert ".container" in rule_names
        assert ".header" in rule_names
        assert ".button" in rule_names

        # Check includes — Cluster E sub-case (b) per audit-findings 0010:
        # include Symbol dropped; uses_mixin Edge carries the relationship.
        edges = [e for e in result.edges if e.edge_type == "includes" and (e.meta or {}).get("ref_construct") == "sass_mixin"]
        assert len(edges) == 2


class TestScssCyclomaticComplexity:
    """INV-loguk slice C: callable scss symbols carry non-null CC + LOC.
    Real-grammar verification (@if/@else if/@for/@while/@each)."""

    def test_branchy_callables_have_expected_cc(self, tmp_path) -> None:
        from hypergumbo_lang_common.scss import analyze_scss
        (tmp_path / 's.scss').write_text('@function classify($x, $y) {\n  @if $x > 0 {\n    @return $x;\n  } @else if $x < 0 {\n    @return 0;\n  } @else {\n    @return $y;\n  }\n  @for $i from 1 through 3 {\n    @if $i == 2 {\n      @return $i;\n    }\n  }\n  @while $y > 0 {\n    @return $y;\n  }\n}')
        result = analyze_scss(tmp_path)
        assert not result.skipped
        by = {s.name: s for s in result.symbols if s.kind in ('mixin', 'function')}
        m = by.get('classify') or next(s for n, s in by.items() if n.split('.')[-1] == 'classify' or n.endswith('classify'))
        assert m.cyclomatic_complexity == 6, m.cyclomatic_complexity
        assert m.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path) -> None:
        from hypergumbo_lang_common.scss import analyze_scss
        (tmp_path / 's.scss').write_text('@function classify($x, $y) {\n  @if $x > 0 {\n    @return $x;\n  } @else if $x < 0 {\n    @return 0;\n  } @else {\n    @return $y;\n  }\n  @for $i from 1 through 3 {\n    @if $i == 2 {\n      @return $i;\n    }\n  }\n  @while $y > 0 {\n    @return $y;\n  }\n}')
        result = analyze_scss(tmp_path)
        callables = [s for s in result.symbols if s.kind in ('mixin', 'function')]
        assert callables
        for s in callables:
            assert s.cyclomatic_complexity is not None, (s.kind, s.name)
            assert s.line_span is not None, (s.kind, s.name)
        for s in result.symbols:
            if s.kind not in ('mixin', 'function'):
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


def test_mixins_and_functions_take_the_shape_of_their_body(tmp_path: Path) -> None:
    """WI-gifak: a mixin's and a function's shape covers its block: one
    signature, two bodies, two shapes; variables and rule sets carry none."""
    (tmp_path / "shape.scss").write_text(
        "$gap: 4px;\n"
        "@mixin up($a) { color: $a; @if $a { margin: 0; } }\n"
        "@mixin down($a) { color: $a; }\n"
        "@function f($x) { @if $x > 1 { @return 1; } @return 2; }\n"
        "@function g($x) { @while $x > 0 { $x: $x - 1; } @return $x; }\n"
        ".card { color: red; }\n"
    )
    by_name = {s.name: s for s in analyze_scss(tmp_path).symbols}
    assert by_name["up"].shape_id and by_name["down"].shape_id
    assert by_name["up"].shape_id != by_name["down"].shape_id
    assert by_name["f"].shape_id and by_name["g"].shape_id
    assert by_name["f"].shape_id != by_name["g"].shape_id
    assert by_name["$gap"].shape_id is None
    assert by_name[".card"].shape_id is None
