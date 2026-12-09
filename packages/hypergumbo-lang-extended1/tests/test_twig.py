# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/template_scopes.py
"""Tests for the Twig template analyzer."""

import re
from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_lang_extended1 import twig as twig_module
from hypergumbo_lang_extended1.twig import (
    analyze_twig,
    find_twig_files,
    is_twig_tree_sitter_available,
)
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX


def make_twig_file(tmp_path: Path, name: str, content: str) -> Path:
    """Create a Twig file in the temp directory."""
    file_path = tmp_path / name
    file_path.parent.mkdir(parents=True, exist_ok=True)
    file_path.write_text(content)
    return file_path


class TestFindTwigFiles:
    """Tests for find_twig_files function."""

    def test_finds_twig_files(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "base.twig", "{% block content %}{% endblock %}")
        make_twig_file(tmp_path, "templates/page.twig", "{% extends 'base.twig' %}")
        files = find_twig_files(tmp_path)
        assert len(files) == 2
        names = {f.name for f in files}
        assert names == {"base.twig", "page.twig"}

    def test_finds_html_twig_files(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "base.html.twig", "{% block content %}{% endblock %}")
        files = find_twig_files(tmp_path)
        assert len(files) == 1
        assert files[0].name == "base.html.twig"

    def test_empty_directory(self, tmp_path: Path) -> None:
        files = find_twig_files(tmp_path)
        assert files == []


class TestIsTwigTreeSitterAvailable:
    """Tests for is_twig_tree_sitter_available function."""

    def test_returns_true_when_available(self) -> None:
        result = is_twig_tree_sitter_available()
        assert result is True

    def test_returns_false_when_unavailable(self) -> None:
        with patch.object(twig_module._analyzer, "_check_grammar_available", return_value=False):
            assert twig_module.is_twig_tree_sitter_available() is False


class TestAnalyzeTwig:
    """Tests for analyze_twig function."""

    def test_skips_when_unavailable(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", "Hello")
        with patch.object(twig_module._analyzer, "_check_grammar_available", return_value=False):
            with pytest.warns(UserWarning, match="twig analysis skipped"):
                result = twig_module.analyze_twig(tmp_path)
        assert result.skipped is True
        assert "not available" in result.skip_reason

    def test_empty_repo(self, tmp_path: Path) -> None:
        result = analyze_twig(tmp_path)
        assert result.symbols == []
        assert result.run is not None
        assert result.run.files_analyzed == 0

    def test_extracts_extends(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "page.twig", '{% extends "base.html.twig" %}')
        result = analyze_twig(tmp_path)
        assert not result.skipped
        # Cluster E sub-case (b) per audit-findings 0010: extends Symbol was
        # dropped; the extends_template Edge carries the relationship.
        edge = next((e for e in result.edges if e.edge_type == "extends" and (e.meta or {}).get("ref_construct") == "template"), None)
        assert edge is not None
        assert (edge.meta or {}).get("template") == "base.html.twig"

    def test_extends_creates_edge(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "page.twig", '{% extends "base.html.twig" %}')
        result = analyze_twig(tmp_path)
        edge = next((e for e in result.edges if e.edge_type == "extends" and (e.meta or {}).get("ref_construct") == "template"), None)
        assert edge is not None

    def test_extracts_block(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", """{% block content %}
Hello World
{% endblock %}""")
        result = analyze_twig(tmp_path)
        block = next((s for s in result.symbols if s.kind == "block"), None)
        assert block is not None
        assert block.name == "content"
        assert "{% block content %}" in block.signature

    def test_extracts_multiple_blocks(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", """{% block header %}Header{% endblock %}
{% block content %}Content{% endblock %}
{% block footer %}Footer{% endblock %}""")
        result = analyze_twig(tmp_path)
        blocks = [s for s in result.symbols if s.kind == "block"]
        assert len(blocks) == 3
        names = {b.name for b in blocks}
        assert names == {"header", "content", "footer"}

    def test_extracts_include_directive(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", '{% include "partials/header.twig" %}')
        result = analyze_twig(tmp_path)
        # Cluster E sub-case (b) per audit-findings 0010: include Symbol was
        # dropped; the includes_template Edge carries the relationship.
        edge = next((e for e in result.edges if e.edge_type == "includes" and (e.meta or {}).get("ref_construct") == "template"), None)
        assert edge is not None
        assert (edge.meta or {}).get("template") == "partials/header.twig"

    def test_include_creates_edge(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", '{% include "partials/header.twig" %}')
        result = analyze_twig(tmp_path)
        edge = next((e for e in result.edges if e.edge_type == "includes" and (e.meta or {}).get("ref_construct") == "template"), None)
        assert edge is not None

    def test_extracts_include_function(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", "{{ include('partials/header.twig') }}")
        result = analyze_twig(tmp_path)
        # Cluster E sub-case (b) per audit-findings 0010: include Symbol was
        # dropped; the includes_template Edge (form='function', origin="test", origin_run_id="test") carries it.
        edge = next(
            (e for e in result.edges if e.edge_type == "includes" and (e.meta or {}).get("ref_construct") == "template"
             and (e.meta or {}).get("form") == "function"),
            None,
        )
        assert edge is not None
        assert "partials/header.twig" in edge.dst

    def test_extracts_macro(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "macros.twig", """{% macro button(text) %}
<button>{{ text }}</button>
{% endmacro %}""")
        result = analyze_twig(tmp_path)
        macro = next((s for s in result.symbols if s.kind == "macro"), None)
        assert macro is not None
        assert macro.name == "button"
        assert "{% macro button() %}" in macro.signature

    def test_extracts_for_loop(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", """{% for item in items %}
{{ item.name }}
{% endfor %}""")
        result = analyze_twig(tmp_path)
        for_loop = next((s for s in result.symbols if s.kind == "for_loop"), None)
        assert for_loop is not None
        assert "for item in items" in for_loop.name
        assert for_loop.meta.get("loop_variable") == "item"
        assert for_loop.meta.get("iterable") == "items"

    def test_extracts_conditional(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", """{% if user %}
Hello, {{ user.name }}!
{% endif %}""")
        result = analyze_twig(tmp_path)
        conditional = next((s for s in result.symbols if s.kind == "conditional"), None)
        assert conditional is not None
        assert "if user" in conditional.name
        assert conditional.meta.get("condition") == "user"

    def test_extracts_function_call(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", "{{ date('now') }}")
        result = analyze_twig(tmp_path)
        func = next((s for s in result.symbols if s.kind == "call_site"), None)
        assert func is not None
        assert func.name == "date"
        assert func.meta.get("arg_count") == 1
        assert func.meta.get("call_kind") == "function"

    def test_analysis_run_metadata(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", "{% block content %}{% endblock %}")
        result = analyze_twig(tmp_path)
        assert result.run is not None
        assert result.run.pass_id == "twig"
        assert result.run.execution_id.startswith("uuid:")
        assert result.run.duration_ms >= 0
        assert result.run.files_analyzed == 1

    def test_multiple_files(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "base.twig", "{% block content %}{% endblock %}")
        make_twig_file(tmp_path, "page.twig", '{% extends "base.twig" %}')
        result = analyze_twig(tmp_path)
        assert result.run is not None
        assert result.run.files_analyzed == 2

    def test_pass_id(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", "{% block content %}{% endblock %}")
        result = analyze_twig(tmp_path)
        block = next((s for s in result.symbols if s.kind == "block"), None)
        assert block is not None
        assert block.origin == ["twig"]

    def test_stable_ids(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", "{% block content %}{% endblock %}")
        result = analyze_twig(tmp_path)
        block = next((s for s in result.symbols if s.kind == "block"), None)
        assert block is not None
        # INV-dulah: node.id and stable_id are minted together by
        # make_doc_symbol_ids; node.id is the canonical ADR-0036
        # "{lang}:{path}:{start}-{end}:{name}:{kind}" (was the doc-family
        # kind-third/name-last order, which put the kind word in the span slot).
        # Parsed RIGHT-anchored, the way the canonical parser does
        # (span, name, kind = parts[-3:]), so a colon in the path cannot shift it.
        _head, _span, _name, _kind = block.id.rsplit(":", 3)
        assert _head.startswith("twig:"), block.id
        assert re.match(r"^\d+-\d+$", _span), block.id
        assert _kind == block.kind, block.id
        assert block.stable_id.startswith(STABLE_ID_PREFIX)

    def test_all_symbols_have_canonical_stable_id(self, tmp_path: Path) -> None:
        """Every emitted symbol's stable_id is the canonical sha256 form.

        WI-rijup: stable_id must be ``hgstableid<N>:<16hex>`` rather than the raw
        composite ``Symbol.id``. Reuses the complete-template fixture so the
        assertion runs over blocks, for_loops, conditionals, and call_sites.
        """
        make_twig_file(tmp_path, "page.html.twig", """{% extends "base.html.twig" %}

{% block title %}My Page{% endblock %}

{% block content %}
  {% include "partials/header.twig" %}

  {% for item in items %}
    <li>{{ item.name }}</li>
  {% endfor %}

  {% if user %}
    <p>Hello, {{ user.name }}!</p>
  {% endif %}

  {{ date('now') }}
{% endblock %}""")
        result = analyze_twig(tmp_path)
        assert len(result.symbols) >= 1
        pattern = re.compile(r"^" + STABLE_ID_PREFIX + r"[0-9a-f]{16}$")
        for sym in result.symbols:
            assert pattern.match(sym.stable_id), (
                f"non-canonical stable_id: {sym.stable_id!r} (kind={sym.kind})"
            )

    def test_every_id_names_the_symbols_own_kind(self, tmp_path: Path) -> None:
        """ADR-0036 Ruling 2: the id's kind word IS ``Symbol.kind``, for every
        kind twig emits, and the stable id hashes that same word.

        A call site was minted with the word ``function_call`` on a
        ``kind="call_site"`` Symbol, and ``make_doc_symbol_ids`` feeds one word
        to both ids, so the stable id hashed it too. Every directive below is
        at the top level, so each stable id is hashed with an empty scope.
        """
        from hypergumbo_core.analyze.base import make_doc_stable_id

        make_twig_file(tmp_path, "page.twig", """{% block title %}T{% endblock %}
{% macro field(name) %}x{% endmacro %}
{% for item in items %}x{% endfor %}
{% if user %}x{% endif %}
{{ dump(items) }}
{{ path('home') }}""")
        result = analyze_twig(tmp_path)
        kinds = sorted(s.kind for s in result.symbols)
        assert kinds == [
            "block", "call_site", "call_site", "conditional", "for_loop", "macro",
        ], kinds
        for symbol in result.symbols:
            _head, _span, id_name, id_kind = symbol.id.rsplit(":", 3)
            assert id_kind == symbol.kind, symbol.id
            assert symbol.stable_id == make_doc_stable_id(
                "twig", symbol.path, symbol.kind, id_name, 0, 0,
            ), (symbol.kind, symbol.name)

    def test_span_info(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "template.twig", "{% block content %}{% endblock %}")
        result = analyze_twig(tmp_path)
        block = next((s for s in result.symbols if s.kind == "block"), None)
        assert block is not None
        assert block.span is not None
        assert block.span.start_line >= 1

    def test_complete_template(self, tmp_path: Path) -> None:
        """Test a complete Twig template."""
        make_twig_file(tmp_path, "page.html.twig", """{% extends "base.html.twig" %}

{% block title %}My Page{% endblock %}

{% block content %}
  {% include "partials/header.twig" %}

  {% for item in items %}
    <li>{{ item.name }}</li>
  {% endfor %}

  {% if user %}
    <p>Hello, {{ user.name }}!</p>
  {% endif %}

  {{ include('partials/footer.twig') }}
{% endblock %}""")
        result = analyze_twig(tmp_path)

        # Check extends + includes — Cluster E sub-case (b) per
        # audit-findings 0010: Symbols dropped; Edges carry the relations.
        extends_edge_check = next(
            (e for e in result.edges if e.edge_type == "extends" and (e.meta or {}).get("ref_construct") == "template"
             and (e.meta or {}).get("template") == "base.html.twig"),
            None,
        )
        assert extends_edge_check is not None

        # Check blocks
        blocks = [s for s in result.symbols if s.kind == "block"]
        assert len(blocks) == 2
        block_names = {b.name for b in blocks}
        assert block_names == {"title", "content"}

        # Check for loop
        for_loops = [s for s in result.symbols if s.kind == "for_loop"]
        assert len(for_loops) == 1

        # Check conditional
        conditionals = [s for s in result.symbols if s.kind == "conditional"]
        assert len(conditionals) == 1

        # Check edges
        extends_edges = [e for e in result.edges if e.edge_type == "extends" and (e.meta or {}).get("ref_construct") == "template"]
        assert len(extends_edges) == 1
        include_edges = [e for e in result.edges if e.edge_type == "includes" and (e.meta or {}).get("ref_construct") == "template"]
        assert len(include_edges) == 2

    def test_extends_with_single_quotes(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "page.twig", "{% extends 'base.html.twig' %}")
        result = analyze_twig(tmp_path)
        # Cluster E sub-case (b) per audit-findings 0010: extends Symbol was
        # dropped; the extends_template Edge carries the relationship.
        edge = next((e for e in result.edges if e.edge_type == "extends" and (e.meta or {}).get("ref_construct") == "template"), None)
        assert edge is not None
        assert (edge.meta or {}).get("template") == "base.html.twig"


class TestControlFlowLabelsByKeyword:
    """A control-flow arm labels the scope chain by its keyword only, never
    its condition or loop expression (owner, 2026-11-30, as Blade's):
    ``if``, ``elseif``, ``else``, ``for`` and the ``else`` arm of a ``for``.
    A declared name (``block content``, ``macro m``) keeps its label."""

    @staticmethod
    def _sid(name: str, scope: tuple[str, ...], path: str = "t.twig") -> str:
        from hypergumbo_core.analyze.base import make_doc_stable_id

        return make_doc_stable_id("twig", path, "call_site", name, 0, 0, list(scope))

    @staticmethod
    def _calls(tmp_path: Path, text: str) -> list:
        make_twig_file(tmp_path, "t.twig", text)
        return [s for s in analyze_twig(tmp_path).symbols if s.kind == "call_site"]

    def test_the_condition_text_is_not_hashed(self, tmp_path: Path) -> None:
        a = self._calls(tmp_path / "a", "{% if user %}{{ greet() }}{% endif %}\n")
        b = self._calls(tmp_path / "b", "{% if admin %}{{ greet() }}{% endif %}\n")
        c = self._calls(tmp_path / "c", "{% for x in xs %}{{ greet() }}{% endfor %}\n")
        d = self._calls(tmp_path / "d", "{% for y in ys %}{{ greet() }}{% endfor %}\n")
        assert a[0].stable_id == b[0].stable_id == self._sid("greet", ("if",))
        assert c[0].stable_id == d[0].stable_id == self._sid("greet", ("for",))

    def test_arms_and_loops_differ(self, tmp_path: Path) -> None:
        calls = self._calls(
            tmp_path,
            "{% if a %}{{ f() }}{% elseif b %}{{ f() }}{% else %}{{ f() }}{% endif %}\n"
            "{% for x in xs %}{{ g() }}{% else %}{{ g() }}{% endfor %}\n{{ g() }}{{ f() }}\n",
        )
        got = [(s.name, s.stable_id) for s in calls]
        assert got == [
            ("f", self._sid("f", ("if",))), ("f", self._sid("f", ("elseif",))),
            ("f", self._sid("f", ("else",))),
            ("g", self._sid("g", ("for",))), ("g", self._sid("g", ("else",))),
            ("g", self._sid("g", ())), ("f", self._sid("f", ())),
        ]
        assert len({sid for _, sid in got}) == len(got)

    def test_elseif_conditional_sits_beside_its_if(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import make_doc_stable_id

        make_twig_file(tmp_path, "t.twig",
                       "{% block b %}{% if a %}x{% elseif c %}y{% endif %}{% endblock %}\n")
        conds = {s.name: s for s in analyze_twig(tmp_path).symbols if s.kind == "conditional"}
        for name in ("if a", "elseif c"):
            assert conds[name].stable_id == make_doc_stable_id(
                "twig", "t.twig", "conditional", name, 0, 0, ["block b"])

    def test_named_scopes_keep_their_base_ids(self, tmp_path: Path) -> None:
        """Control, pinned from the base arm (1f7bc8914): a block and a macro
        are labelled by their names, as before."""
        make_twig_file(tmp_path, "t.twig",
                       "{% block content %}\n{{ greet(user) }}\n"
                       "{% macro m(x) %}{{ inner(x) }}{% endmacro %}\n{% endblock %}\n")
        got = {(s.kind, s.name): s.stable_id.split(":", 1)[1]
               for s in analyze_twig(tmp_path).symbols}
        assert got == {
            ("block", "content"): "cd8b61064896793a",
            ("call_site", "greet"): "79a5192a6dd37f24",
            ("macro", "m"): "ced68cf41a9e565e",
            ("call_site", "inner"): "717ca18c5ba96e20",
        }

    def test_same_keyword_arms_in_one_scope_still_tie(self, tmp_path: Path) -> None:
        """Accepted by the ruling: two ``if`` blocks in one scope give a symbol
        in each one input; the per-file occurrence split orders them."""
        calls = self._calls(
            tmp_path, "{% if a %}{{ f() }}{% endif %}{% if b %}{{ f() }}{% endif %}\n")
        assert calls[0].stable_id == calls[1].stable_id == self._sid("f", ("if",))

    def test_stray_arm_and_closer(self, tmp_path: Path) -> None:
        """An arm or closer with no open block of its kind changes nothing;
        an arm ends what the previous arm left open."""
        calls = self._calls(
            tmp_path,
            "{% else %}{% endif %}{{ f() }}\n"
            "{% if a %}{% for x in xs %}{% else %}{{ g() }}{% endfor %}"
            "{% for y in ys %}{% else %}{{ h() }}{% endif %}{{ k() }}\n")
        got = [(s.name, s.stable_id) for s in calls]
        assert got == [
            ("f", self._sid("f", ())), ("g", self._sid("g", ("if", "else"))),
            ("h", self._sid("h", ("if", "else"))), ("k", self._sid("k", ())),
        ]


# --- Macro calls (WI-zobos) ----------------------------------------------------
#
# A macro call is a ``calls`` edge from the macro it stands in (else the
# template's file) to the macro, when the template itself holds it: through
# ``_self.m()`` (qualified) or a name a ``{% import _self as a %}`` /
# ``{% from _self import m as a %}`` binds where the call stands (import). Another
# template's macro stays an unresolved edge with what the site says (WI-jukag).

_FORMS = "{% macro input(name) %}<input name=\"{{ name }}\">{% endmacro %}\n"


def _call_edges(result: AnalysisResult) -> list:
    return [e for e in result.edges if e.edge_type == "calls"]


def _macro(result: AnalysisResult, name: str):
    return next(s for s in result.symbols if s.kind == "macro" and s.name == name)


class TestMacroCalls:
    """Same-template macro calls are edges; other templates' are unresolved."""

    def test_the_items_repro(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "a.twig", _FORMS + (
            "{% import _self as forms %}\n{{ forms.input('x') }}\n{{ _self.input('y') }}\n"))
        result = analyze_twig(tmp_path)
        got = sorted((e.src, e.dst, e.line, e.resolved_by) for e in _call_edges(result))
        file_id, macro = "twig:a.twig:1-1:file:file", _macro(result, "input").id
        assert got == [(file_id, macro, 3, "import"), (file_id, macro, 4, "qualified")]
        assert all(e.evidence_type == "ast_call_direct" for e in _call_edges(result))
        # The call sites stay symbols, and no edge starts at one.
        assert sorted(s.name for s in result.symbols if s.kind == "call_site") == ["_self.input", "forms.input"]

    def test_a_call_in_a_macro_comes_from_the_macro(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "a.twig", _FORMS + (
            "{% macro field(n) %}\n  {% import _self as me %}\n  <div>{{ me.input(n) }}</div>\n"
            "{% endmacro %}\n{{ _self.field('x') }}\n"))
        result = analyze_twig(tmp_path)
        got = sorted((e.src, e.dst, e.resolved_by) for e in _call_edges(result))
        assert got == sorted([
            (_macro(result, "field").id, _macro(result, "input").id, "import"),
            ("twig:a.twig:1-1:file:file", _macro(result, "field").id, "qualified"),
        ])

    def test_a_macros_import_is_its_own(self, tmp_path: Path) -> None:
        """Twig's macro scoping: an import in a macro or a block binds only
        there and overrides the template's; the template's binds everywhere."""
        make_twig_file(tmp_path, "a.twig", (
            "{% import 'other.twig' as f %}\n" + _FORMS
            + "{% macro one() %}{% import _self as g %}{{ g.input(1) }}{% endmacro %}\n"
            "{% macro two() %}{{ g.input(2) }}{{ f.input(3) }}{% endmacro %}\n"
            "{% block body %}{% import _self as f %}{{ f.input(4) }}{% endblock %}\n"
            "{{ f.input(5) }}\n"))
        result = analyze_twig(tmp_path)
        by_line = {e.line: e for e in _call_edges(result)}
        assert by_line[3].dst == _macro(result, "input").id
        assert by_line[3].src == _macro(result, "one").id
        assert by_line[4].dst_ref.module_path == "other.twig"
        assert len([e for e in _call_edges(result) if e.line == 4]) == 1  # g is one's alone
        assert by_line[5].dst == _macro(result, "input").id
        assert not by_line[6].is_resolved

    def test_from_self_import(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "a.twig", _FORMS + (
            "{% from _self import input as in_field, input %}\n{{ in_field('a') }}\n{{ input('b') }}\n"))
        result = analyze_twig(tmp_path)
        got = sorted((e.line, e.dst, e.resolved_by) for e in _call_edges(result))
        macro = _macro(result, "input").id
        assert got == [(3, macro, "import"), (4, macro, "import")]

    def test_another_templates_macro_is_unresolved(self, tmp_path: Path) -> None:
        """Even when the named template is in the tree: a template name is
        resolved by loader paths the source does not state (WI-jukag)."""
        make_twig_file(tmp_path, "forms.twig", _FORMS)
        make_twig_file(tmp_path, "page.twig", (
            "{% import 'forms.twig' as forms %}\n{% from \"forms.twig\" import input as f %}\n"
            "{{ forms.input('a', 'b') }}\n{{ f('c') }}\n"))
        result = analyze_twig(tmp_path)
        got = sorted(
            (e.line, e.is_resolved, e.meta.get("qualifier"), e.dst_ref.module_path, e.meta["argument_count"])
            for e in _call_edges(result)
        )
        assert got == [(3, False, "forms", "forms.twig", 2), (4, False, None, "forms.twig", 1)]

    def test_what_is_no_macro_call(self, tmp_path: Path) -> None:
        """A Twig function, a variable's method, an attribute's method; a
        namespace alias called as a macro, a macro alias used as a namespace."""
        make_twig_file(tmp_path, "a.twig", _FORMS + (
            "{{ path('home') }}\n{{ input('x') }}\n{{ user.name() }}\n{{ a.b.input() }}\n"
            "{% import _self as g %}{% from _self import input as h %}\n{{ g('x') }}\n{{ h.input('y') }}\n"))
        assert _call_edges(analyze_twig(tmp_path)) == []

    def test_one_alias_imported_twice_in_one_scope_is_unresolved(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "a.twig", _FORMS + (
            "{% import _self as f %}\n{% import 'other.twig' as f %}\n{{ f.input(1) }}\n"))
        (edge,) = _call_edges(analyze_twig(tmp_path))
        assert not edge.is_resolved
        assert edge.meta["qualifier"] == "f"
        assert edge.dst_ref is None

    def test_self_names_no_macro_of_the_template(self, tmp_path: Path) -> None:
        make_twig_file(tmp_path, "a.twig", _FORMS + "{{ _self.missing(1) }}\n")
        (edge,) = _call_edges(analyze_twig(tmp_path))
        assert not edge.is_resolved
        assert (edge.meta["callee_name"], edge.meta["qualifier"]) == ("missing", "_self")
        assert edge.dst_ref is None

    def test_an_embed_body_sees_only_its_own_imports(self, tmp_path: Path) -> None:
        """Twig: "Imported macros are not available in the body of embed tags,
        you need to explicitly re-import macros inside the tag." An alias
        imported at the template's level or in an enclosing block is not
        bound inside an embed; one imported inside it is, and after the
        embed closes the outer one is bound again. ``_self.m()`` inside an
        embed is left unresolved."""
        make_twig_file(tmp_path, "a.twig", _FORMS + (
            "{% import _self as f %}\n"
            "{% block outer %}{% import _self as b %}\n"
            "{% embed 'card.twig' %}\n"
            "  {% import _self as g %}\n"
            "  {% block content %}{{ f.input(1) }}{{ b.input(2) }}{{ g.input(3) }}{{ _self.input(4) }}{% endblock %}\n"
            "{% endembed %}\n"
            "{{ b.input(5) }}{% endblock %}\n"
            "{{ f.input(6) }}\n"))
        result = analyze_twig(tmp_path)
        macro = _macro(result, "input").id
        # Line 6: g.input bound, _self.input unresolved, f / b no macro call there.
        assert sorted((e.line, e.dst == macro, e.resolved_by) for e in _call_edges(result)) == [
            (6, False, None), (6, True, "import"), (8, True, "import"), (9, True, "import"),
        ]

    def test_calls_outside_an_output_directive(self, tmp_path: Path) -> None:
        """In ``set``, ``if``, a filter chain and a concatenation."""
        make_twig_file(tmp_path, "a.twig", _FORMS + (
            "{% set x = _self.input('a') %}\n{% if _self.input('b') %}{% endif %}\n"
            "{{ _self.input('c')|raw }}\n{{ 'a' ~ _self.input('d') }}\n"))
        result = analyze_twig(tmp_path)
        assert sorted(e.line for e in _call_edges(result)) == [2, 3, 4, 5]
