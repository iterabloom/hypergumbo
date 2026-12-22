# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/template_scopes.py
"""Tests for Blade template analyzer."""
from pathlib import Path

from hypergumbo_core.overload_arity import scoped_stable_id
from hypergumbo_lang_extended1.blade import analyze_blade


class TestAnalyzeBlade:
    """Tests for Blade template analysis."""

    def test_detects_section(self, tmp_path: Path) -> None:
        (tmp_path / "page.blade.php").write_text("@section('content')\n<h1>Hello</h1>\n@endsection")
        result = analyze_blade(tmp_path)
        names = [s.name for s in result.symbols]
        assert "content" in names
        assert any(s.kind == "section" for s in result.symbols)

    def test_detects_yield(self, tmp_path: Path) -> None:
        (tmp_path / "layout.blade.php").write_text("<body>\n@yield('content')\n</body>")
        result = analyze_blade(tmp_path)
        names = [s.name for s in result.symbols]
        assert "content" in names
        assert any(s.kind == "yield" for s in result.symbols)

    def test_detects_extends(self, tmp_path: Path) -> None:
        # ADR-0027 Cluster E sub-case (b) shape 3 (audit-findings 0010,
        # WI-kunag): @extends now emits a companion extends_template Edge,
        # not a Symbol. The relationship is still represented in the graph.
        (tmp_path / "page.blade.php").write_text("@extends('layouts.app')")
        result = analyze_blade(tmp_path)
        assert any(
            e.edge_type == "extends" and (e.meta or {}).get("ref_construct") == "template"
            and (e.meta or {}).get("template") == "layouts.app"
            for e in result.edges
        )
        # No `extends`-kind Symbol after the fold.
        assert not any(s.kind == "extends" for s in result.symbols)

    def test_detects_component(self, tmp_path: Path) -> None:
        (tmp_path / "page.blade.php").write_text("@component('alert')\nDanger!\n@endcomponent")
        result = analyze_blade(tmp_path)
        names = [s.name for s in result.symbols]
        assert "alert" in names
        assert any(s.kind == "component" for s in result.symbols)

    def test_symbols_have_blade_language(self, tmp_path: Path) -> None:
        (tmp_path / "x.blade.php").write_text("@section('nav')\n@endsection")
        result = analyze_blade(tmp_path)
        assert all(s.language == "blade" for s in result.symbols)

    def test_empty_dir_returns_empty(self, tmp_path: Path) -> None:
        result = analyze_blade(tmp_path)
        assert result.symbols == []

    def test_multiple_directives(self, tmp_path: Path) -> None:
        content = "@extends('layouts.app')\n@section('title')\nHello\n@endsection\n@yield('footer')"
        (tmp_path / "page.blade.php").write_text(content)
        result = analyze_blade(tmp_path)
        # 2 Symbols (section, yield) + 1 Edge (extends_template — see WI-kunag, origin="test", origin_run_id="test")
        assert len(result.symbols) == 2
        assert any(e.edge_type == "extends" and (e.meta or {}).get("ref_construct") == "template" for e in result.edges)

    def test_double_quoted_names(self, tmp_path: Path) -> None:
        (tmp_path / "page.blade.php").write_text('@section("content")\n@endsection')
        result = analyze_blade(tmp_path)
        assert any(s.name == "content" for s in result.symbols)


def _sid(kind: str, name: str, scope: tuple[str, ...], path: str = "t.blade.php") -> str:
    """The stable id a symbol nested in ``scope`` must carry."""
    return scoped_stable_id(kind=kind, lang="blade", path=path, name=name, scope=list(scope))


def _at(result, line: int, kind: str, name: str):
    """The one symbol of ``kind`` and ``name`` on ``line``."""
    found = [s for s in result.symbols
             if s.span.start_line == line and s.kind == kind and s.name == name]
    assert len(found) == 1, (line, kind, name, [(s.span.start_line, s.kind, s.name)
                                                for s in result.symbols])
    return found[0]


def _extends(result) -> list[tuple[int, str]]:
    return [(e.line, (e.meta or {}).get("template")) for e in result.edges
            if e.edge_type == "extends"]


class TestDirectiveArguments:
    """A directive with more than its name still counts (WI-pihor)."""

    def test_second_argument_keeps_the_directive(self, tmp_path: Path) -> None:
        (tmp_path / "t.blade.php").write_text(
            "@extends('layouts.app', ['title' => 'Home'])\n"
            "<title>@yield('title', 'Default')</title>\n"
            "@section('content')\n"
            "  @component('outer')\n"
            "    @component('alert', ['type' => 'danger'])\n"
            "      @yield('inside')\n"
            "    @endcomponent\n"
            "    @yield('after')\n"
            "  @endcomponent\n"
            "@endsection\n"
            "@yield('tail')\n")
        result = analyze_blade(tmp_path)
        assert _extends(result) == [(1, "layouts.app")]
        assert _at(result, 2, "yield", "title").stable_id == _sid("yield", "title", ())
        assert _at(result, 5, "component", "alert").stable_id == _sid(
            "component", "alert", ("content", "outer"))
        assert _at(result, 6, "yield", "inside").stable_id == _sid(
            "yield", "inside", ("content", "outer", "alert"))
        # the inner @endcomponent closes the inner component, not the outer one
        assert _at(result, 8, "yield", "after").stable_id == _sid(
            "yield", "after", ("content", "outer"))
        assert _at(result, 11, "yield", "tail").stable_id == _sid("yield", "tail", ())

    def test_arguments_across_lines(self, tmp_path: Path) -> None:
        (tmp_path / "t.blade.php").write_text(
            "@component('outer')\n"
            "  @component('alert', [\n"
            "      'msg' => fn($a) => strtoupper(\"(\" . $a),\n"
            "  ])\n"
            "    @yield('inside')\n"
            "  @endcomponent\n"
            "  @yield('after')\n"
            "@endcomponent\n"
            "@extends(\n  'layouts.multi'\n)\n")
        result = analyze_blade(tmp_path)
        assert _at(result, 5, "yield", "inside").stable_id == _sid(
            "yield", "inside", ("outer", "alert"))
        assert _at(result, 7, "yield", "after").stable_id == _sid("yield", "after", ("outer",))
        assert _extends(result) == [(9, "layouts.multi")]

    def test_inline_section_is_not_a_block(self, tmp_path: Path) -> None:
        (tmp_path / "t.blade.php").write_text(
            "@section('main')\n"
            "  @section('title', 'Home')\n"
            "  @section($name, 'v')\n"
            "  @yield('in_main')\n"
            "@endsection\n")
        result = analyze_blade(tmp_path)
        assert not any(s.name == "title" for s in result.symbols)
        assert _at(result, 4, "yield", "in_main").stable_id == _sid(
            "yield", "in_main", ("main",))

    def test_dynamic_block_closer_pops_its_own_block(self, tmp_path: Path) -> None:
        (tmp_path / "t.blade.php").write_text(
            "@section('main')\n"
            "  @component($componentName)\n"
            "    @yield('inside_dynamic')\n"
            "  @endcomponent\n"
            "  @yield('after_dynamic')\n"
            "  @section($dynamicSection)\n"
            "    @yield('in_dyn_section')\n"
            "  @endsection\n"
            "  @yield('after_dyn_section')\n"
            "@endsection\n")
        result = analyze_blade(tmp_path)
        for line, name in ((3, "inside_dynamic"), (5, "after_dynamic"),
                           (7, "in_dyn_section"), (9, "after_dyn_section")):
            assert _at(result, line, "yield", name).stable_id == _sid("yield", name, ("main",))
        assert [s.name for s in result.symbols] == [
            "main", "inside_dynamic", "after_dynamic", "in_dyn_section", "after_dyn_section"]


class TestNonDirectives:
    """Comments, escapes, @verbatim and PHP blocks hold no directives."""

    def test_text_that_blade_does_not_compile(self, tmp_path: Path) -> None:
        (tmp_path / "t.blade.php").write_text(
            "{{-- @section('commented') --}}\n"
            "@yield('first')\n"
            "@@yield('escaped')\n"
            "<a href=\"mailto:x@yield('email')\">m</a>\n"
            "@verbatim\n  @section('verb')\n@endverbatim\n"
            "@php\n  $s = \"@section('php')\";\n@endphp\n"
            "<?php echo '@section(\"raw\")'; ?>\n"
            "@php($x = '@yield(\"inline_php\")')\n"
            "@yield('last')\n")
        result = analyze_blade(tmp_path)
        assert [(s.span.start_line, s.name) for s in result.symbols] == [
            (2, "first"), (13, "last")]
        assert _at(result, 13, "yield", "last").stable_id == _sid("yield", "last", ())

    def test_unterminated_regions_hold_nothing_back(self, tmp_path: Path) -> None:
        (tmp_path / "t.blade.php").write_text(
            "{{-- note\n@yield('a')\n@verbatim\n@yield('b')\n@php\n@yield('c')\n<?php\n")
        result = analyze_blade(tmp_path)
        assert [s.name for s in result.symbols] == ["a", "b", "c"]


class TestMalformedBlade:
    """Malformed templates still yield their symbols."""

    def test_stray_closers_and_unclosed_section(self, tmp_path: Path) -> None:
        (tmp_path / "t.blade.php").write_text(
            "@section('a')\n"
            "  @yield('in_a')\n"
            "@endcomponent\n"
            "  @yield('still_in_a')\n"
            "@endsection\n"
            "@endsection\n"
            "@section('unclosed')\n"
            "  @yield('to_eof')\n"
            "@component('open'\n"
            "@yield('after_bad_args')\n")
        result = analyze_blade(tmp_path)
        assert _at(result, 4, "yield", "still_in_a").stable_id == _sid(
            "yield", "still_in_a", ("a",))
        assert _at(result, 8, "yield", "to_eof").stable_id == _sid(
            "yield", "to_eof", ("unclosed",))
        # an argument list that never closes is no directive
        assert _at(result, 10, "yield", "after_bad_args").stable_id == _sid(
            "yield", "after_bad_args", ("unclosed",))


class TestIdParsesBack:
    """A quoted view name may hold ':' (Laravel's ``package::view``); the id's
    name slot folds it to '.' so the id parses back into its five slots
    (ADR-0036 Ruling 1). Symbol.name and the edge's meta keep the literal."""

    def test_package_view_name_in_a_symbol(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import make_symbol_id
        from hypergumbo_core.spec_validator import _check_id_format

        page = tmp_path / "t.blade.php"
        page.write_text("@component('mail::button')\n@endcomponent\n")
        result = analyze_blade(tmp_path)
        (sym,) = result.symbols
        assert sym.name == "mail::button"
        assert sym.id == make_symbol_id(
            "blade", str(page), 1, 1, "mail::button", "component",
        )
        assert sym.id.endswith(":1-1:mail..button:component")
        assert _check_id_format(result.symbols) == []

    def test_package_view_name_in_an_extends_target(self, tmp_path: Path) -> None:
        from hypergumbo_core.ir import symbol_name_slot

        (tmp_path / "t.blade.php").write_text("@extends('pkg::layouts.app')\n")
        result = analyze_blade(tmp_path)
        (edge,) = result.edges
        assert edge.meta["template"] == "pkg::layouts.app"
        assert edge.dst.split(":")[-3:] == ["0-0", "pkg..layouts.app", "template"]
        assert symbol_name_slot(edge.dst) == "pkg..layouts.app"


class TestControlFlowScopes:
    """A conditional or loop directive opens a scope, labelled by the
    keyword of its arm only, never its condition (WI-tadam; decision C1's
    rule): ``@yield('x')`` in ``@if`` and in ``@else``, or a component in
    a ``@foreach`` and outside it, tied."""

    def test_if_else_and_foreach(self, tmp_path: Path) -> None:
        (tmp_path / "t.blade.php").write_text(
            "@if($a)\n@yield('x')\n@elseif($b)\n@yield('x')\n@else\n@yield('x')\n@endif\n"
            "@foreach($xs as $x)\n@component('alert')\n@endcomponent\n@endforeach\n"
            "@component('alert')\n@endcomponent\n@yield('x')\n")
        result = analyze_blade(tmp_path)
        assert _at(result, 2, "yield", "x").stable_id == _sid("yield", "x", ("@if",))
        assert _at(result, 4, "yield", "x").stable_id == _sid("yield", "x", ("@elseif",))
        assert _at(result, 6, "yield", "x").stable_id == _sid("yield", "x", ("@else",))
        assert _at(result, 9, "component", "alert").stable_id == _sid(
            "component", "alert", ("@foreach",))
        # Control: outside every directive the chain is empty, as before.
        assert _at(result, 12, "component", "alert").stable_id == _sid("component", "alert", ())
        assert _at(result, 14, "yield", "x").stable_id == _sid("yield", "x", ())
        assert len({s.stable_id for s in result.symbols}) == len(result.symbols) == 6

    def test_the_condition_is_not_hashed(self, tmp_path: Path) -> None:
        (tmp_path / "a.blade.php").write_text("@if($user->admin)\n@yield('x')\n@endif\n")
        (tmp_path / "b.blade.php").write_text("@if ( $other )\n@yield('x')\n@endif\n")
        result = analyze_blade(tmp_path)
        by_path = {s.path.rsplit("/", 1)[-1]: s for s in result.symbols}
        assert by_path["a.blade.php"].stable_id == _sid(
            "yield", "x", ("@if",), path="a.blade.php")
        assert by_path["b.blade.php"].stable_id == _sid(
            "yield", "x", ("@if",), path="b.blade.php")

    def test_nesting_with_sections_and_closers(self, tmp_path: Path) -> None:
        (tmp_path / "t.blade.php").write_text(
            "@section('content')\n"
            "  @forelse($xs as $x)\n    @yield('row')\n  @empty\n    @yield('none')\n"
            "  @endforelse\n"
            "  @unless($a)\n    @yield('u')\n  @else\n    @yield('u')\n  @endunless\n"
            "  @switch($t)\n    @case(1)\n      @yield('c')\n    @case(2)\n      @yield('c2')\n"
            "    @default\n      @yield('d')\n  @endswitch\n"
            "  @for($i = 0; $i < 3; $i++)\n    @while($w)\n      @yield('w')\n"
            "    @endwhile\n    @yield('f')\n  @endfor\n"
            "  @auth\n    @yield('in')\n  @elseauth('admin')\n    @yield('in')\n  @endauth\n"
            "  @isset($x)\n    @empty($y)\n      @yield('e')\n    @endempty\n  @endisset\n"
            "  @hasSection('nav')\n    @yield('nav')\n  @endif\n"
            "  @yield('after')\n"
            "@endsection\n")
        result = analyze_blade(tmp_path)
        c = ("content",)
        expect = [
            (3, "row", c + ("@forelse",)), (5, "none", c + ("@empty",)),
            (8, "u", c + ("@unless",)), (10, "u", c + ("@else",)),
            (14, "c", c + ("@case",)), (16, "c2", c + ("@case",)),
            (18, "d", c + ("@default",)),
            (22, "w", c + ("@for", "@while")), (24, "f", c + ("@for",)),
            (27, "in", c + ("@auth",)), (29, "in", c + ("@elseauth",)),
            (33, "e", c + ("@isset", "@empty")),
            (37, "nav", c + ("@hasSection",)),
            (39, "after", c),
        ]
        for line, name, scope in expect:
            assert _at(result, line, "yield", name).stable_id == _sid("yield", name, scope), (
                line, name)
        assert _at(result, 1, "section", "content").stable_id == _sid("section", "content", ())

    def test_a_section_closer_closes_what_it_holds(self, tmp_path: Path) -> None:
        """A block closer pops back to its block, as before: an ``@if`` left
        open inside a section ends with it; a stray ``@endif`` pops nothing;
        an ``@if`` never closed scopes to the end of the file."""
        (tmp_path / "t.blade.php").write_text(
            "@section('a')\n  @if($x)\n@endsection\n@yield('out')\n@endif\n@yield('still_out')\n"
            "@if($c)\n@foreach($a as $b)\n@else\n@yield('in_else')\n@endif\n"
            "@foreach($a as $b)\n@yield('to_eof')\n")
        result = analyze_blade(tmp_path)
        # an arm ends what the previous arm left open
        assert _at(result, 10, "yield", "in_else").stable_id == _sid(
            "yield", "in_else", ("@else",))
        assert _at(result, 4, "yield", "out").stable_id == _sid("yield", "out", ())
        assert _at(result, 6, "yield", "still_out").stable_id == _sid("yield", "still_out", ())
        assert _at(result, 13, "yield", "to_eof").stable_id == _sid(
            "yield", "to_eof", ("@foreach",))

    def test_not_directives(self, tmp_path: Path) -> None:
        """An escaped ``@@if``, an ``@if`` in a comment or an e-mail address,
        an ``@if(`` whose argument list never closes, and a word that only
        starts like a directive (``@iffy``) open nothing."""
        (tmp_path / "t.blade.php").write_text(
            "@@if($a)\n{{-- @foreach($x as $y) --}}\nme@if.com\n@iffy\n@yield('a')\n"
            "@if($unclosed\n@yield('b')\n")
        result = analyze_blade(tmp_path)
        assert _at(result, 5, "yield", "a").stable_id == _sid("yield", "a", ())
        assert _at(result, 7, "yield", "b").stable_id == _sid("yield", "b", ())


class TestDocumentedConditionalsAndOpaqueBlocks:
    """Corrections from the Blade documentation check (laravel.com/docs 12.x
    and 13.x, read 2026-11-30): ``@context`` / ``@endcontext`` and
    ``@hasstack`` (closed by ``@endif``) are conditionals, and an unknown
    paired directive (a ``Blade::if`` custom conditional, ``@push``) is an
    opaque block that arms and closers inside it cannot reach past."""

    def _sids(self, tmp_path: Path, text: str) -> dict[str, str]:
        (tmp_path / "t.blade.php").write_text(text)
        return {s.name: s.stable_id for s in analyze_blade(tmp_path).symbols}

    def test_context_is_a_conditional(self, tmp_path: Path) -> None:
        got = self._sids(tmp_path, "@context('canonical')\n@yield('c')\n@endcontext\n@yield('after')\n")
        assert got == {"c": _sid("yield", "c", ("@context",)),
                       "after": _sid("yield", "after", ())}

    def test_hasstack_endif_does_not_close_the_outer_if(self, tmp_path: Path) -> None:
        """``@hasstack`` was skipped while its ``@endif`` closed the
        ENCLOSING ``@if``: ``x``, still inside that ``@if``, lost its label."""
        got = self._sids(
            tmp_path, "@if($a)\n@hasstack('list')\n@yield('in')\n@endif\n@yield('x')\n@endif\n"
            "@yield('out')\n")
        assert got == {"in": _sid("yield", "in", ("@if", "@hasstack")),
                       "x": _sid("yield", "x", ("@if",)),
                       "out": _sid("yield", "out", ())}

    def test_an_else_inside_a_custom_conditional_stays_inside(self, tmp_path: Path) -> None:
        """``p``, ``q`` and ``r`` all carry exactly the outer ``@if`` label.
        Stated limit: a custom conditional is not a scope (its name says
        nothing a template can check), so ``p`` and ``q``, in its two arms,
        are not told apart; before, the ``@else`` relabelled the outer
        ``@if`` and ``q`` and ``r`` took ``@else``."""
        got = self._sids(
            tmp_path, "@if($a)\n@disk('s')\n@yield('p')\n@else\n@yield('q')\n@enddisk\n"
            "@yield('r')\n@else\n@yield('s')\n@endif\n")
        assert {n: got[n] for n in ("p", "q", "r")} == {
            n: _sid("yield", n, ("@if",)) for n in ("p", "q", "r")}
        # Once ``@enddisk`` ends the opaque block, an arm reaches the ``@if``.
        assert got["s"] == _sid("yield", "s", ("@else",))

    def test_negated_custom_and_closers_inside_opaque_blocks(self, tmp_path: Path) -> None:
        """``@unlessdisk ... @enddisk`` is opaque too; an ``@endif`` and an
        ``@elsedisk`` inside it leave the outer ``@if`` alone; a known
        conditional opened inside an opaque block works as anywhere."""
        got = self._sids(
            tmp_path,
            "@if($a)\n@unlessdisk('l')\n@elsedisk('m')\n@endif\n@yield('u')\n@enddisk\n"
            "@push('js')\n@if($b)\n@yield('in_push')\n@endif\n@endpush\n@yield('v')\n@endif\n")
        assert got == {"u": _sid("yield", "u", ("@if",)),
                       "in_push": _sid("yield", "in_push", ("@if", "@if")),
                       "v": _sid("yield", "v", ("@if",))}

    def test_an_unknown_directive_without_its_closer_changes_nothing(self, tmp_path: Path) -> None:
        """Control: with no ``@enddisk`` in the file, ``@disk`` is no block,
        and the ``@else`` is the outer ``@if``'s arm, as before."""
        got = self._sids(
            tmp_path, "@if($a)\n@disk('s')\n@yield('p')\n@else\n@yield('q')\n@endif\n@yield('r')\n")
        assert got == {"p": _sid("yield", "p", ("@if",)), "q": _sid("yield", "q", ("@else",)),
                       "r": _sid("yield", "r", ())}

    def test_hasstack_has_no_closer_of_its_own(self, tmp_path: Path) -> None:
        """The page closes ``@hasstack`` with ``@endif`` only; an
        ``@endhasstack`` is no directive and ends nothing."""
        got = self._sids(
            tmp_path, "@if($a)\n@hasstack('l')\n@endhasstack\n@yield('x')\n@endif\n@endif\n")
        assert got == {"x": _sid("yield", "x", ("@if", "@hasstack"))}


def _includes(result) -> list[tuple[int, str, str]]:
    """``(line, template, dst)`` of each ``includes`` edge, in order."""
    return [(e.line, (e.meta or {}).get("template"), e.dst) for e in result.edges
            if e.edge_type == "includes"]


def _stand_in(name: str) -> str:
    """The template stand-in an ``@extends`` of ``name`` ends on."""
    from hypergumbo_core.analyze.base import make_symbol_id

    return make_symbol_id("blade", f"template:{name}", 0, 0, name, "template")


class TestIncludeEdges:
    """``@include`` and its documented relatives emit an ``includes`` edge
    from the including template to the included view (WI-tadam): its file
    node when ``resources/views/<dotted name as a path>.blade.php`` is in the
    tree, else the template stand-in ``@extends`` ends on."""

    def _views(self, tmp_path: Path, files: dict[str, str]) -> Path:
        views = tmp_path / "resources" / "views"
        for rel, text in files.items():
            (views / rel).parent.mkdir(parents=True, exist_ok=True)
            (views / rel).write_text(text)
        return views

    def test_in_tree_view_and_stand_in(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import make_file_id

        views = self._views(tmp_path, {
            "page.blade.php": "@include('partials.row')\n@include('partials.gone', ['a' => 1])\n",
            "partials/row.blade.php": "<tr></tr>\n",
        })
        result = analyze_blade(tmp_path)
        page = views / "page.blade.php"
        edges = [e for e in result.edges if e.edge_type == "includes"]
        assert {e.src for e in edges} == {make_file_id("blade", str(page))}
        assert _includes(result) == [
            (1, "partials.row", make_file_id("blade", "resources/views/partials/row.blade.php")),
            (2, "partials.gone", _stand_in("partials.gone")),
        ]
        assert all(e.evidence_type == "include" and e.meta["ref_construct"] == "template"
                   for e in edges)

    def test_relative_from_a_nested_template(self, tmp_path: Path) -> None:
        """The view root is the tree's ``resources/views``, not the including
        file's directory; a package view (``pkg::x``) is never in the tree."""
        from hypergumbo_core.analyze.base import make_file_id

        self._views(tmp_path, {
            "admin/users/index.blade.php": "@include('partials.row')\n@include('row')\n"
                                           "@include('pkg::partials.row')\n",
            "partials/row.blade.php": "<tr></tr>\n",
            "admin/users/row.blade.php": "<tr></tr>\n",
        })
        result = analyze_blade(tmp_path)
        assert _includes(result) == [
            (1, "partials.row", make_file_id("blade", "resources/views/partials/row.blade.php")),
            (2, "row", _stand_in("row")),
            (3, "pkg::partials.row", _stand_in("pkg::partials.row")),
        ]

    def test_documented_relatives(self, tmp_path: Path) -> None:
        self._views(tmp_path, {"t.blade.php": (
            "@includeIf('a', ['x' => 1])\n"
            "@includeWhen($ok, 'b', ['x' => 1])\n"
            "@includeUnless($ok, 'c')\n"
            "@includeFirst(['d', \"e\"], ['x' => 1])\n"
            "@includeIsolated('f')\n"
            "@each('g', $jobs, 'job')\n"
            "@each('h', $jobs, 'job', 'i')\n"
            "@each('j', $jobs, 'job', 'raw|No jobs.')\n")})
        result = analyze_blade(tmp_path)
        assert [(line, name) for line, name, _ in _includes(result)] == [
            (1, "a"), (2, "b"), (3, "c"), (4, "d"), (4, "e"), (5, "f"), (6, "g"),
            (7, "h"), (7, "i"), (8, "j")]

    def test_no_literal_no_edge(self, tmp_path: Path) -> None:
        """A view named by an expression, a commented-out or escaped include,
        and one in a ``@verbatim`` block emit nothing; neither does the
        condition of ``@includeWhen`` when the view is not a literal."""
        self._views(tmp_path, {"t.blade.php": (
            "@include($view)\n@includeWhen($ok, $view)\n@includeFirst($views)\n"
            "{{-- @include('a') --}}\n@@include('b')\n@verbatim\n@include('c')\n@endverbatim\n"
            "@include('d'\n")})
        assert _includes(analyze_blade(tmp_path)) == []

    def test_includes_add_no_symbol_and_move_no_id(self, tmp_path: Path) -> None:
        """Control: an include opens no scope and is no symbol. The same
        template with each include line blanked has the same symbols, with
        the same node ids and stable ids."""
        with_includes = ("@section('s')\n@include('a')\n@yield('y')\n@if($a)\n"
                         "@includeWhen($a, 'b')\n@component('c')\n@endcomponent\n@endif\n@endsection\n")
        blanked = "\n".join("" if line.startswith("@include") else line
                            for line in with_includes.split("\n"))
        self._views(tmp_path, {"t.blade.php": with_includes})
        first = analyze_blade(tmp_path)
        assert len(_includes(first)) == 2
        self._views(tmp_path, {"t.blade.php": blanked})
        second = analyze_blade(tmp_path)
        assert _includes(second) == []
        assert [(s.id, s.stable_id) for s in first.symbols] == [
            (s.id, s.stable_id) for s in second.symbols]
        assert len(first.symbols) == 3

    def test_destinations_parse_back(self, tmp_path: Path) -> None:
        """No destination has an ``<unknown>`` slot: each parses into five
        slots with the view's name in the name slot."""
        from hypergumbo_core.ir import symbol_name_slot

        self._views(tmp_path, {"t.blade.php": "@include('pkg::a.b')\n@include('x.y')\n"})
        dsts = [dst for _, _, dst in _includes(analyze_blade(tmp_path))]
        assert [symbol_name_slot(d) for d in dsts] == ["pkg..a.b", "x.y"]
        assert not any("<unknown>" in d for d in dsts)


def _component_edges(result) -> list[tuple[int, str, str, bool]]:
    """``(line, tag, dst, is_resolved)`` of each component ``imports`` edge."""
    return [(e.line, e.meta["component_name"], e.dst, e.is_resolved) for e in result.edges
            if e.edge_type == "imports"]


def _component_stand_in(name: str) -> str:
    from hypergumbo_core.analyze.base import make_symbol_id

    return make_symbol_id("blade", f"component:{name}", 0, 0, name, "component")


class TestComponentTags:
    """A ``<x-name>`` component tag emits an ``imports`` edge from the
    template to the component, as a Vue, Svelte or Astro component tag does
    (WI-tadam): to its class (``app/View/Components/<Studly path>.php``) or
    else its view (``resources/views/components/<path>.blade.php``, then
    ``.../<path>/index.blade.php``) when that file is in the tree, else to a
    component stand-in."""

    def _tree(self, tmp_path: Path, files: dict[str, str]) -> None:
        for rel, text in files.items():
            (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / rel).write_text(text)

    def test_class_view_index_and_stand_in(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import make_file_id

        self._tree(tmp_path, {
            "resources/views/page.blade.php": (
                "<x-alert type=\"error\" />\n<x-forms.input name=\"a\"/>\n"
                "<x-card>\n  body\n</x-card>\n<x-alert-box/>\n<x-missing/>\n"),
            "app/View/Components/Alert.php": "<?php class Alert {}\n",
            "resources/views/components/alert.blade.php": "<div></div>\n",
            "resources/views/components/forms/input.blade.php": "<input>\n",
            "resources/views/components/card/index.blade.php": "<div></div>\n",
            "app/View/Components/AlertBox.php": "<?php class AlertBox {}\n",
        })
        result = analyze_blade(tmp_path)
        assert _component_edges(result) == [
            (1, "x-alert", make_file_id("php", "app/View/Components/Alert.php"), True),
            (2, "x-forms.input", make_file_id(
                "blade", "resources/views/components/forms/input.blade.php"), True),
            (3, "x-card", make_file_id(
                "blade", "resources/views/components/card/index.blade.php"), True),
            (6, "x-alert-box", make_file_id("php", "app/View/Components/AlertBox.php"), True),
            (7, "x-missing", _component_stand_in("missing"), False),
        ]
        page = tmp_path / "resources/views/page.blade.php"
        edges = [e for e in result.edges if e.edge_type == "imports"]
        assert {e.src for e in edges} == {make_file_id("blade", str(page))}
        assert {e.meta["source_path"] for e in edges} == {"resources/views/page.blade.php"}
        assert {e.evidence_type for e in edges} == {"import"}

    def test_nested_class_names_are_studly_per_segment(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import make_file_id

        self._tree(tmp_path, {
            "t.blade.php": "<x-user.profile-card/>\n<x-user_menu/>\n",
            "app/View/Components/User/ProfileCard.php": "<?php\n",
            "app/View/Components/UserMenu.php": "<?php\n",
        })
        assert [dst for _, _, dst, _ in _component_edges(analyze_blade(tmp_path))] == [
            make_file_id("php", "app/View/Components/User/ProfileCard.php"),
            make_file_id("php", "app/View/Components/UserMenu.php"),
        ]

    def test_package_component_is_a_stand_in_that_parses_back(self, tmp_path: Path) -> None:
        from hypergumbo_core.ir import symbol_name_slot

        self._tree(tmp_path, {"t.blade.php": "<x-mail::message>\nHi\n</x-mail::message>\n"})
        ((line, tag, dst, resolved),) = _component_edges(analyze_blade(tmp_path))
        assert (line, tag, dst, resolved) == (
            1, "x-mail::message", _component_stand_in("mail::message"), False)
        assert symbol_name_slot(dst) == "mail..message"

    def test_not_components(self, tmp_path: Path) -> None:
        """A slot of the enclosing component, the dynamic component (its
        name is an expression), a closing tag, a tag in a Blade comment or
        a ``@verbatim`` block, and ordinary elements emit nothing."""
        self._tree(tmp_path, {"t.blade.php": (
            "<x-panel>\n<x-slot name=\"title\">T</x-slot>\n<x-slot:footer>F</x-slot>\n"
            "<x-dynamic-component :component=\"$c\" />\n</x-panel>\n"
            "{{-- <x-alert/> --}}\n@verbatim\n<x-alert/>\n@endverbatim\n"
            "<div x-data=\"{}\"></div><xalert/>\n")})
        assert _component_edges(analyze_blade(tmp_path)) == [
            (1, "x-panel", _component_stand_in("panel"), False)]

    def test_tags_add_no_symbol_and_move_no_id(self, tmp_path: Path) -> None:
        """Control: a component tag is no symbol and opens no scope; the same
        template with the tags blanked has the same symbols and ids."""
        with_tags = ("@section('s')\n<x-alert>\n@yield('y')\n</x-alert>\n"
                     "@component('c')\n<x-b/>\n@endcomponent\n@endsection\n")
        blanked = "\n".join("" if "<x-" in line or "</x-" in line else line
                            for line in with_tags.split("\n"))
        self._tree(tmp_path, {"t.blade.php": with_tags})
        first = analyze_blade(tmp_path)
        assert len(_component_edges(first)) == 2
        self._tree(tmp_path, {"t.blade.php": blanked})
        second = analyze_blade(tmp_path)
        assert _component_edges(second) == []
        assert [(s.id, s.stable_id) for s in first.symbols] == [
            (s.id, s.stable_id) for s in second.symbols]
        assert len(first.symbols) == 3


def test_one_template_that_raises_is_skipped_alone(tmp_path: Path, monkeypatch) -> None:
    """A template whose reading raises is recorded in ``failed_files`` with an
    ``analysis_error`` reason, and the other templates are read: the pass
    goes on. What the template added before the raise is kept."""
    from hypergumbo_lang_extended1 import blade

    for name in ("bad", "ok"):
        (tmp_path / f"{name}.blade.php").write_text(f"@section('{name}')\n<x-alert/>\n@endsection\n")
    real = blade._component_dst

    def raising(name: str, blade_file: Path, rel_path: str) -> tuple[str, bool]:
        if blade_file.name.startswith("bad"):
            raise RecursionError("maximum recursion depth exceeded")
        return real(name, blade_file, rel_path)

    monkeypatch.setattr(blade, "_component_dst", raising)
    result = blade.analyze_blade(tmp_path)
    reasons = {Path(f["path"]).name: f["reason"] for f in result.run.failed_files}
    assert reasons["bad.blade.php"].startswith("analysis_error: symbols: RecursionError: ")
    assert "ok.blade.php" not in reasons
    assert any(Path(e.meta.get("source_path", "")).name == "ok.blade.php" for e in result.edges)
