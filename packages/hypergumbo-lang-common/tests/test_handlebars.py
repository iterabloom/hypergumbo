# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Handlebars template analyzer."""
from pathlib import Path

from hypergumbo_core.overload_arity import scoped_stable_id
from hypergumbo_lang_common.handlebars import analyze_handlebars


class TestAnalyzeHandlebars:
    """Tests for Handlebars template analysis."""

    def test_detects_partial(self, tmp_path: Path) -> None:
        (tmp_path / "page.hbs").write_text("{{> header}}\n<h1>Hello</h1>")
        result = analyze_handlebars(tmp_path)
        names = [s.name for s in result.symbols]
        assert "header" in names
        assert any(s.kind == "partial" for s in result.symbols)

    def test_detects_quoted_partial(self, tmp_path: Path) -> None:
        (tmp_path / "page.hbs").write_text('{{> "shared/footer"}}')
        result = analyze_handlebars(tmp_path)
        assert any(s.name == "shared/footer" for s in result.symbols)

    def test_detects_builtin_block(self, tmp_path: Path) -> None:
        (tmp_path / "list.hbs").write_text("{{#each items}}\n<li>{{this}}</li>\n{{/each}}")
        result = analyze_handlebars(tmp_path)
        assert any(s.name == "each" and s.kind == "block" for s in result.symbols)

    def test_detects_custom_helper_block(self, tmp_path: Path) -> None:
        (tmp_path / "card.hbs").write_text("{{#markdown}}\n# Hello\n{{/markdown}}")
        result = analyze_handlebars(tmp_path)
        assert any(s.name == "markdown" and s.kind == "helper" for s in result.symbols)

    def test_if_is_builtin_block(self, tmp_path: Path) -> None:
        (tmp_path / "cond.hbs").write_text("{{#if show}}\nvisible\n{{/if}}")
        result = analyze_handlebars(tmp_path)
        assert any(s.name == "if" and s.kind == "block" for s in result.symbols)

    def test_handlebars_extension(self, tmp_path: Path) -> None:
        (tmp_path / "page.handlebars").write_text("{{> nav}}")
        result = analyze_handlebars(tmp_path)
        assert len(result.symbols) == 1

    def test_symbols_have_handlebars_language(self, tmp_path: Path) -> None:
        (tmp_path / "x.hbs").write_text("{{> header}}")
        result = analyze_handlebars(tmp_path)
        assert all(s.language == "handlebars" for s in result.symbols)

    def test_empty_dir_returns_empty(self, tmp_path: Path) -> None:
        result = analyze_handlebars(tmp_path)
        assert result.symbols == []

    def test_multiple_partials(self, tmp_path: Path) -> None:
        (tmp_path / "page.hbs").write_text("{{> header}}\n{{> content}}\n{{> footer}}")
        result = analyze_handlebars(tmp_path)
        names = [s.name for s in result.symbols]
        assert "header" in names
        assert "content" in names
        assert "footer" in names


class TestTildePartial:
    """A partial call with whitespace control is still a partial (WI-zisar)."""

    def test_tilde_partials_emit_symbols(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{~> lead}}\n{{> plain}}\n{{~> both~}}\n{{#if a}}{{~> inner}}{{/if}}\n")
        result = analyze_handlebars(tmp_path)
        partials = {(s.span.start_line, s.name): s for s in result.symbols
                    if s.kind == "partial"}
        assert set(partials) == {(1, "lead"), (2, "plain"), (3, "both"), (4, "inner")}
        assert partials[(4, "inner")].stable_id == scoped_stable_id(
            kind="partial", lang="handlebars", path="t.hbs", name="inner", scope=("if a",))
        assert partials[(1, "lead")].span.start_col == 0


def _sid(kind: str, name: str, scope: tuple[str, ...], path: str = "t.hbs") -> str:
    """The stable id a symbol nested in ``scope`` must carry."""
    return scoped_stable_id(kind=kind, lang="handlebars", path=path, name=name, scope=scope)


def _at(result, line: int, kind: str, name: str):
    """The one symbol of ``kind`` and ``name`` on ``line``."""
    found = [s for s in result.symbols
             if s.span.start_line == line and s.kind == kind and s.name == name]
    assert len(found) == 1, (line, kind, name, [(s.span.start_line, s.kind, s.name)
                                                for s in result.symbols])
    return found[0]


class TestBlockForms:
    """Every block opener form pushes a scope its closer pops (WI-dolad)."""

    def test_tilde_opener_is_a_block(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{#each outer}}\n  {{~#each inner}}\n    {{> row}}\n  {{~/each}}\n"
            "  {{> after}}\n{{/each}}\n")
        result = analyze_handlebars(tmp_path)
        inner = ("each outer", "each inner")
        assert _at(result, 2, "block", "each").stable_id == _sid("block", "each", inner)
        assert _at(result, 3, "partial", "row").stable_id == _sid("partial", "row", inner)
        # {{~/each}} closes the inner block, not the outer one
        assert _at(result, 5, "partial", "after").stable_id == _sid(
            "partial", "after", ("each outer",))

    def test_trailing_tilde_stays_out_of_the_label(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{~#each items~}}\n  {{> row}}\n{{~/each~}}\n{{> after}}\n")
        result = analyze_handlebars(tmp_path)
        assert _at(result, 2, "partial", "row").stable_id == _sid(
            "partial", "row", ("each items",))
        assert _at(result, 4, "partial", "after").stable_id == _sid("partial", "after", ())

    def test_split_line_opener(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{#each outer}}\n  {{#each\n     inner}}\n    {{> row}}\n  {{/each}}\n"
            "  {{> after}}\n{{/each}}\n")
        result = analyze_handlebars(tmp_path)
        inner = ("each outer", "each inner")
        assert _at(result, 2, "block", "each").stable_id == _sid("block", "each", inner)
        assert _at(result, 4, "partial", "row").stable_id == _sid("partial", "row", inner)
        assert _at(result, 6, "partial", "after").stable_id == _sid(
            "partial", "after", ("each outer",))

    def test_partial_block_and_inline_partial(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            '{{#if user}}\n  {{#> layout title="t"}}\n    {{> row}}\n  {{/layout}}\n'
            '  {{#*inline "sidebar"}}\n    {{> side}}\n  {{/inline}}\n'
            "  {{> after}}\n{{/if}}\n")
        result = analyze_handlebars(tmp_path)
        layout = ("if user", '> layout title="t"')
        inline = ("if user", '*inline "sidebar"')
        assert _at(result, 2, "partial", "layout").stable_id == _sid("partial", "layout", layout)
        assert _at(result, 3, "partial", "row").stable_id == _sid("partial", "row", layout)
        assert _at(result, 5, "block", "inline").stable_id == _sid("block", "inline", inline)
        assert _at(result, 6, "partial", "side").stable_id == _sid("partial", "side", inline)
        assert _at(result, 8, "partial", "after").stable_id == _sid(
            "partial", "after", ("if user",))

    def test_partial_block_closer_does_not_pop_a_same_named_helper(
        self, tmp_path: Path,
    ) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{#layout}}\n  {{#> layout}}\n    {{> row}}\n  {{/layout}}\n"
            "  {{> after}}\n{{/layout}}\n")
        result = analyze_handlebars(tmp_path)
        assert _at(result, 3, "partial", "row").stable_id == _sid(
            "partial", "row", ("layout", "> layout"))
        assert _at(result, 5, "partial", "after").stable_id == _sid(
            "partial", "after", ("layout",))

    def test_inverse_section_and_spaced_opener(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{#items}}\n  {{> full}}\n{{/items}}\n{{^items}}\n  {{> empty}}\n{{/items}}\n"
            "{{# if spaced}}\n  {{> sp}}\n{{/if}}\n{{^}}\n")
        result = analyze_handlebars(tmp_path)
        assert _at(result, 2, "partial", "full").stable_id == _sid("partial", "full", ("items",))
        assert _at(result, 4, "helper", "items").stable_id == _sid("helper", "items", ("^items",))
        assert _at(result, 5, "partial", "empty").stable_id == _sid(
            "partial", "empty", ("^items",))
        assert _at(result, 7, "block", "if").stable_id == _sid("block", "if", ("if spaced",))
        assert _at(result, 8, "partial", "sp").stable_id == _sid("partial", "sp", ("if spaced",))

    def test_else_arms_share_the_block_scope(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{#if a}}{{> x}}{{else if b}}{{> y}}{{else}}{{> z}}{{/if}}{{> after}}\n")
        result = analyze_handlebars(tmp_path)
        for name in ("x", "y", "z"):
            assert _at(result, 1, "partial", name).stable_id == _sid("partial", name, ("if a",))
        assert _at(result, 1, "partial", "after").stable_id == _sid("partial", "after", ())


class TestNonConstructs:
    """Comments, raw blocks and escaped mustaches hold no constructs."""

    def test_comment_raw_and_escape(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{!-- {{#if hidden}} {{> ghost}} --}}\n{{! {{> ghost2}} }}\n"
            "\\{{> escaped}}\n{{{{raw}}}}\n  {{> rawp}} {{#if r}}\n{{{{/raw}}}}\n"
            "\\\\{{> real}}\n{{> after}}\n")
        result = analyze_handlebars(tmp_path)
        names = {s.name for s in result.symbols}
        assert not names & {"ghost", "ghost2", "escaped", "rawp", "if"}
        assert _at(result, 4, "helper", "raw").stable_id == _sid("helper", "raw", ("raw",))
        assert _at(result, 7, "partial", "real").stable_id == _sid("partial", "real", ())
        assert _at(result, 8, "partial", "after").stable_id == _sid("partial", "after", ())

    def test_unterminated_comment_and_raw_block(self, tmp_path: Path) -> None:
        # an unclosed {{!-- ends at the next }}; an unclosed raw block holds nothing back
        (tmp_path / "t.hbs").write_text(
            "{{!-- note }}\n{{> one}}\n{{{{raw}}}}\n{{> two}}\n")
        result = analyze_handlebars(tmp_path)
        assert _at(result, 2, "partial", "one").stable_id == _sid("partial", "one", ())
        assert _at(result, 4, "partial", "two").stable_id == _sid("partial", "two", ())


class TestMalformed:
    """Malformed templates still yield their symbols."""

    def test_mismatched_closer_is_ignored(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{#each outer}}\n  {{/if}}\n  {{> b}}\n{{/each}}\n")
        result = analyze_handlebars(tmp_path)
        assert _at(result, 3, "partial", "b").stable_id == _sid("partial", "b", ("each outer",))

    def test_unclosed_block_scopes_to_end_of_file(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text("{{#with ctx}}\n  {{> c}}\n")
        result = analyze_handlebars(tmp_path)
        assert _at(result, 2, "partial", "c").stable_id == _sid("partial", "c", ("with ctx",))

    def test_unterminated_tag_ends_at_the_next_tag(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text("{{#each items\n{{> c}}\n{{#if")
        result = analyze_handlebars(tmp_path)
        # the opener without }} still yields its symbol but opens no block
        assert _at(result, 1, "block", "each").stable_id == _sid(
            "block", "each", ("each items",))
        assert _at(result, 2, "partial", "c").stable_id == _sid("partial", "c", ())
        assert _at(result, 3, "block", "if").stable_id == _sid("block", "if", ("if",))


class TestIdParsesBack:
    """A partial name may hold a ':'; the id's name slot folds it to '.' so
    the id parses back into its five slots (ADR-0036 Ruling 1)."""

    def test_colon_in_a_partial_name(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import make_symbol_id
        from hypergumbo_core.spec_validator import _check_id_format

        page = tmp_path / "page.hbs"
        page.write_text("<p>\n{{> admin:header}}\n")
        result = analyze_handlebars(tmp_path)
        (sym,) = result.symbols
        assert sym.name == "admin:header"
        assert sym.id == make_symbol_id(
            "handlebars", str(page), 2, 2, "admin:header", "partial",
        )
        assert sym.id.endswith(":2-2:admin.header:partial")
        assert _check_id_format(result.symbols) == []


class TestBlockNamesReadWhole:
    """A block helper's name is its whole path, as Handlebars' lexer reads an
    identifier (``-`` is part of one, ``.`` and ``/`` join path segments):
    ``each-in`` was cut to ``each`` (a built-in, so kind ``block``) and
    ``my.helper`` to ``my`` (WI-tadam)."""

    def test_hyphen_and_dot_names(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{#each-in obj as |k v|}}\n  {{> row}}\n{{/each-in}}\n"
            "{{#my.helper a}}x{{/my.helper}}\n{{#my.other}}y{{/my.other}}\n"
            "{{#in-element el}}z{{/in-element}}\n{{#each items}}w{{/each}}\n"
            "{{#*my-decorator}}d{{/my-decorator}}\n{{^some-list}}e{{/some-list}}\n"
            "{{#path/to.h}}p{{/path/to.h}}\n"
        )
        result = analyze_handlebars(tmp_path)
        each_in = _at(result, 1, "helper", "each-in")
        assert each_in.stable_id == _sid("helper", "each-in", ("each-in obj as |k v|",))
        assert each_in.span.end_col == len("{{#each-in")
        # the closer pops the block: ``row`` is inside, nothing after is
        assert _at(result, 2, "partial", "row").stable_id == _sid(
            "partial", "row", ("each-in obj as |k v|",))
        assert _at(result, 4, "helper", "my.helper").stable_id == _sid(
            "helper", "my.helper", ("my.helper a",))
        assert _at(result, 5, "helper", "my.other").stable_id == _sid(
            "helper", "my.other", ("my.other",))
        assert _at(result, 6, "helper", "in-element").stable_id == _sid(
            "helper", "in-element", ("in-element el",))
        # Control: a plain built-in keeps its name, kind and id.
        assert _at(result, 7, "block", "each").stable_id == _sid(
            "block", "each", ("each items",))
        assert _at(result, 8, "helper", "my-decorator").stable_id == _sid(
            "helper", "my-decorator", ("*my-decorator",))
        assert _at(result, 9, "helper", "some-list").stable_id == _sid(
            "helper", "some-list", ("^some-list",))
        assert _at(result, 10, "helper", "path/to.h").stable_id == _sid(
            "helper", "path/to.h", ("path/to.h",))
        assert not [s for s in result.symbols if s.name in ("each", "my", "in", "path")
                    and s.span.start_line != 7]

    def test_raw_block_name_is_whole(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{{{raw-helper}}}}\n  {{> rawp}}\n{{{{/raw-helper}}}}\n{{> after}}\n")
        result = analyze_handlebars(tmp_path)
        assert _at(result, 1, "helper", "raw-helper").stable_id == _sid(
            "helper", "raw-helper", ("raw-helper",))
        assert not [s for s in result.symbols if s.name == "rawp"]
        assert _at(result, 4, "partial", "after").stable_id == _sid("partial", "after", ())

    def test_a_name_ends_where_an_identifier_does(self, tmp_path: Path) -> None:
        """Characters Handlebars does not read in an identifier end the name;
        a tag that does not open with a word character still names nothing."""
        (tmp_path / "t.hbs").write_text(
            "{{#foo=bar}}a{{/foo}}\n{{#each.}}b{{/each}}\n{{#@root.x}}c{{/@root.x}}\n"
            "{{#../up}}d{{/../up}}\n")
        result = analyze_handlebars(tmp_path)
        assert [(s.span.start_line, s.kind, s.name) for s in result.symbols] == [
            (1, "helper", "foo"), (2, "block", "each"),
        ]


class TestDynamicPartial:
    """A dynamic partial is named by its whole subexpression (it was named
    ``(lookup``, so two different lookups in one scope tied)."""

    def test_named_by_its_expression(self, tmp_path: Path) -> None:
        (tmp_path / "t.hbs").write_text(
            "{{> (lookup . 'x')}}\n{{> (lookup . 'y') ctx k=v}}\n"
            "{{> ( concat  \"a\" (lookup . \"b)\") ) }}\n{{~> (whichPartial)~}}\n"
            "{{#> (lookup . 'layout')}}\n  {{> inner}}\n{{/lookup}}\n"
            "{{> plain}}\n"
        )
        result = analyze_handlebars(tmp_path)
        x = _at(result, 1, "partial", "(lookup . 'x')")
        y = _at(result, 2, "partial", "(lookup . 'y')")
        assert x.stable_id == _sid("partial", "(lookup . 'x')", ())
        assert x.stable_id != y.stable_id
        assert x.span.end_col == len("{{> (lookup . 'x')")
        # whitespace collapsed as in a block label; a ``)`` in a string is text
        _at(result, 3, "partial", "( concat \"a\" (lookup . \"b)\") )")
        _at(result, 4, "partial", "(whichPartial)")
        block = _at(result, 5, "partial", "(lookup . 'layout')")
        assert block.stable_id == _sid(
            "partial", "(lookup . 'layout')", ("> (lookup . 'layout')",))
        # Control: a static partial is unchanged.
        assert _at(result, 8, "partial", "plain").stable_id == _sid(
            "partial", "plain", ("> (lookup . 'layout')",))
        assert not {s.name for s in result.symbols} & {"(lookup", "(", "(whichPartial"}

    def test_an_unclosed_subexpression_is_named_to_the_tags_end(
        self, tmp_path: Path,
    ) -> None:
        (tmp_path / "t.hbs").write_text("{{> (lookup . 'x' }}\n{{> after}}\n")
        result = analyze_handlebars(tmp_path)
        _at(result, 1, "partial", "(lookup . 'x'")
        assert _at(result, 2, "partial", "after").stable_id == _sid("partial", "after", ())

    def test_validator_clean(self, tmp_path: Path) -> None:
        from hypergumbo_core.spec_validator import _check_id_format

        (tmp_path / "t.hbs").write_text(
            "{{> (lookup . 'x')}}\n{{#each-in o}}{{/each-in}}\n{{#a.b}}{{/a.b}}\n")
        result = analyze_handlebars(tmp_path)
        assert len(result.symbols) == 3
        assert _check_id_format(result.symbols) == []
