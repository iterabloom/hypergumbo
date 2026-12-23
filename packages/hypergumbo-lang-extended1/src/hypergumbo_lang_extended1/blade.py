# SPDX-License-Identifier: AGPL-3.0-or-later
"""Blade template analyzer using regex patterns.

Laravel Blade is a templating engine for PHP. Blade files (.blade.php) mix
HTML with directives like @section, @yield, @component, @extends, and
control flow (@if, @foreach, @while).

How It Works
------------
Regex-based extraction (no tree-sitter grammar available on PyPI):
1. Find all .blade.php files
2. Mark the text Blade does not compile as directives (:func:`_uncompiled`):
   ``{{-- comments --}}``, ``@verbatim ... @endverbatim``,
   ``@php ... @endphp`` and ``<?php ... ?>``. A region whose end never
   comes is not one (Blade leaves an unclosed ``{{--`` or ``@verbatim`` as
   text and compiles what follows), so it holds nothing back
3. Walk the directives of the whole file in source order (``@name`` not
   after a word character or a second ``@``: ``@@yield`` is Blade's escape,
   ``x@yield`` an e-mail address), reading each argument list to its
   balanced closing parenthesis, across lines and past nested brackets and
   quoted strings (:func:`_arguments`), and tracking the block sections
   and components open around each directive
4. Extract @section('name'), @component and @yield directives as symbols
5. Extract @extends, the include directives and ``<x-...>`` component
   tags as edges

Symbols Extracted
-----------------
- **section**: Named content sections (@section('name'))
- **component**: Component references (@component('name'), with or
  without a data argument)
- **yield**: Yield points for layout inheritance (@yield('name'), with or
  without a default)

Edges Extracted
---------------
- **extends**: layout inheritance — emitted from @extends('name'), with or
  without a data argument.
  Per ADR-0027 Cluster E sub-case (b) (audit-findings 0010), the per-@extends
  Symbol kind was dropped in favour of this companion Edge so the
  layout-inheritance relationship keeps representation in the graph. ``src``
  is the blade file id; ``dst`` is a 6-part dangling id naming the parent
  template (the local Blade scan does not enumerate layouts). Every id goes
  through ``make_symbol_id``, so a ``package::view`` name keeps its ``::`` in
  ``Symbol.name`` / ``meta.template`` and reads ``package..view`` in the id's
  name slot, which parses back into its five slots.
- **includes**: one per view an include directive names (WI-tadam):
  ``@include``, ``@includeIf``, ``@includeWhen`` / ``@includeUnless`` (the
  view is their second argument), ``@includeFirst`` (each view of its
  array), ``@includeIsolated``, and ``@each`` (its item view and its
  optional empty view, unless that is ``raw|`` text). ``src`` is the blade
  file id; ``dst`` is the file node of ``resources/views/<the dotted name
  as a path>.blade.php`` when that file is in the analysed tree, else the
  same template stand-in ``@extends`` ends on. Evidence ``include``, meta
  ``template`` and ``ref_construct`` as Twig's ``include``. A view named by
  an expression emits nothing. An include is no symbol and opens no scope,
  so it moves no stable id.
- **imports**: one per component tag ``<x-name>`` (WI-tadam), the edge a
  Vue, Svelte or Astro component tag emits: ``src`` the blade file, meta
  ``component_name`` (the tag, ``x-alert``) and ``source_path``. ``dst`` is
  the component's class (``app/View/Components/<Studly segments>.php``),
  else its anonymous view (``resources/views/components/<path>.blade.php``,
  then ``.../<path>/index.blade.php``), when that file is in the tree (the
  edge is then resolved), else the dangling id
  ``blade:component:<name>:0-0:<name>:component`` (a package component,
  ``<x-mail::message>``, always). ``<x-slot>`` / ``<x-slot:name>`` (a slot
  of the enclosing component) and ``<x-dynamic-component>`` (named by an
  expression) emit nothing. A tag is no symbol and opens no scope.

Why This Design
---------------
- Blade is the default templating engine for Laravel (PHP)
- Section/yield patterns reveal template inheritance hierarchy
- Component references show composition relationships
- Identity (ADR-0035, WI-tusad): sections, yields and components mint
  ``overload_arity.scoped_stable_id`` over their name, scoped by the block
  sections and components open around them (INV-punig, scheme v9). A
  directive's first argument names it when it is a quoted string; the
  arguments after it (a ``@yield`` default, ``@component`` or ``@extends``
  data) do not enter the id. A section opened by a one-argument
  ``@section(...)`` (``@section('t', 'v')`` is inline: it is not emitted
  and opens nothing) closes at ``@endsection``, ``@stop``, ``@show``,
  ``@overwrite`` or ``@append``, a ``@component`` at ``@endcomponent``. A
  section or component whose name is not a literal (``@component($name)``)
  emits nothing and adds no link to the chain, but is still open, so its
  closer ends it and not the block around it. A closer with no open block
  of its kind is ignored, and a block never closed stays open to the end
  of the file. ``@yield('inner')`` in ``@section('a')`` and in
  ``@section('b')`` are two identities, and deleting the first section
  moves nothing. The same name twice in one block is a same-scope tie,
  which the per-file split pass orders. A control-flow directive opens a
  scope too (WI-tadam), labelled by its arm's keyword only, never its
  condition: ``@if``, ``@elseif``, ``@else`` (and the ``@unless``,
  ``@isset``, ``@empty``, ``@auth``, ``@guest``, ``@env``,
  ``@production``, ``@hasSection``, ``@sectionMissing``, ``@hasstack``,
  ``@can`` / ``@cannot`` / ``@canany``, ``@error``, ``@session`` and
  ``@context`` conditionals with their ``@else...`` arms; which of these the
  Blade page documents is stated at ``_CONDITIONALS``), ``@switch`` with its
  ``@case`` / ``@default``
  arms, and the ``@for``, ``@foreach``, ``@forelse`` (its bare ``@empty``
  arm) and ``@while`` loops. An arm replaces the label of the block it
  continues, so ``@yield('x')`` under ``@if`` and under ``@else`` are two
  identities; two arms of one keyword (two ``@if`` blocks, two ``@case``
  arms) still tie. Every conditional closer ends the innermost open
  conditional. A directive none of the tables knows whose ``@endX`` comes
  later in the file (a ``Blade::if`` custom conditional ``@disk``,
  ``@push``, ``@once``, ``@slot``) is an opaque block: it adds no label,
  and arms and closers inside it do not reach the blocks around it
  (:func:`_opaque_name`). Directive names are read case-sensitively
"""
from __future__ import annotations

import bisect
import posixpath
import re
from pathlib import Path
from typing import Iterator

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import AnalysisRun, Edge, NodeId, PASS_VERSION, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import AnalysisResult, make_file_id, make_symbol_id, skipping_failed_file
from hypergumbo_core.analyze.file_records import file_reference_dst
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import scoped_stable_id
from hypergumbo_core.paths import to_relative_path
from hypergumbo_lang_extended1.template_scopes import close_block

PASS_ID = make_pass_id("blade")

# A directive: @name, not after a word character or a second @ (@@ escapes).
_DIRECTIVE_RE = re.compile(r"(?<![\w@])@(\w+)")
# The opening parenthesis of a directive's arguments, on the directive's line
_ARGS_OPEN_RE = re.compile(r"[ \t]*\(")
# A first argument that names the directive: one quoted string
_NAME_ARG_RE = re.compile(r"""\s*['"]([^'"]+)['"]\s*""")
# Text Blade does not compile as directives, by its opening marker. An
# @php or @verbatim opener is a whole word; ``@php(...)`` is the inline form.
_UNCOMPILED_RE = re.compile(
    r"\{\{--|(?<![\w@])@verbatim\b|(?<![\w@])@php\b(?![ \t]*\()|<\?(?:php\b|=)")
_UNCOMPILED_END = {"{{--": "--}}", "@verbatim": "@endverbatim", "@php": "@endphp"}
#: The directives that name a symbol or an edge
_NAMED = frozenset({"section", "yield", "extends", "component"})
#: The conditional directives. Each opens an ``if`` block that any
#: conditional closer ends.
#:
#: Source: the Laravel Blade page, https://laravel.com/docs/12.x/blade and
#: https://laravel.com/framework/docs/13.x/blade (identical control-flow
#: sections), read 2026-11-30 (a documentation check of this table). The
#: page documents ``if`` / ``elseif`` / ``else`` / ``endif``, ``unless``,
#: ``isset``, ``empty(...)``, ``auth``, ``guest``, ``env``, ``production``,
#: ``hasSection``, ``sectionMissing`` and ``hasstack`` (all three closed by
#: ``@endif``), ``session``, ``context``, ``error`` (with ``@else``),
#: ``switch`` / ``case`` / ``default``, and the ``for``, ``foreach``,
#: ``forelse`` (bare ``@empty`` arm) and ``while`` loops. NOT on the pages
#: read, kept until checked (an entry for a directive that never appears
#: changes no id): ``can``, ``cannot``, ``canany``, their ``@elsecan...``
#: arms and ``@end...`` closers (the authorization page was not read), and
#: the ``@elseauth`` / ``@elseguest`` arms.
#:
#: Stated limits (not established by the pages): that every conditional
#: closer ends the innermost open conditional whatever opened it (the pages
#: never say ``@endauth`` may close an ``@if``; ``@hasSection`` closing with
#: ``@endif`` is consistent with it); that a bare ``@empty`` followed on its
#: line by text starting with ``(`` (``@empty (no rows)``) is read as the
#: conditional ``@empty(...)``, not as the ``@forelse`` arm; and that
#: directive names are matched case-sensitively, in the pages' spellings
#: (``hasSection``, ``hasstack``). A custom ``Blade::if`` conditional is no
#: scope: see :func:`_opaque_name`.
_CONDITIONALS = frozenset({
    "if", "unless", "isset", "empty", "auth", "guest", "env", "production",
    "hasSection", "sectionMissing", "hasstack", "can", "cannot", "canany",
    "error", "session", "context",
})
#: The conditionals the page closes with ``@endif``, not ``@end<name>``.
_ENDIF_CLOSED = frozenset({"hasSection", "sectionMissing", "hasstack"})
#: The directive that opens each control-flow block, by the block it opens.
_FLOW_OPENS = {
    **dict.fromkeys(_CONDITIONALS, "if"),
    "switch": "switch", "for": "for", "foreach": "foreach", "forelse": "forelse",
    "while": "while",
}
#: The directives that start another arm of an open block, by its kind
#: (a bare ``@empty`` is the arm of a ``@forelse``; with arguments it opens
#: a conditional).
_FLOW_ARMS = {
    "elseif": "if", "else": "if", "elseauth": "if", "elseguest": "if",
    "elsecan": "if", "elsecannot": "if", "elsecanany": "if",
    "case": "switch", "default": "switch", "empty": "forelse",
}
#: Which open block each closer ends.
_CLOSES = {"endcomponent": "component", "endsection": "section", "stop": "section",
           "show": "section", "overwrite": "section", "append": "section",
           **{f"end{name.lower()}": "if" for name in _CONDITIONALS
              if name not in _ENDIF_CLOSED},
           "endswitch": "switch", "endfor": "for", "endforeach": "foreach",
           "endforelse": "forelse", "endwhile": "while"}
_PAIRS = {"(": ")", "[": "]", "{": "}"}
#: The directives that include another view, by the positions of the
#: arguments that name one (the Blade page's "Including Subviews" and
#: "Rendering Views for Collections"): ``@includeWhen($c, 'v')`` names it
#: second, ``@includeFirst(['a', 'b'])`` names several, ``@each('v', $xs,
#: 'x', 'empty')`` names the view for each item and the one for an empty
#: collection.
_INCLUDES = {"include": (0,), "includeIf": (0,), "includeWhen": (1,),
             "includeUnless": (1,), "includeFirst": (0,), "includeIsolated": (0,),
             "each": (0, 3)}
#: Where Laravel looks a view up by its dotted name (the
#: ``view_template_laravel`` linker probes the same root).
_VIEWS_ROOT = "resources/views"
#: A component tag, ``<x-name`` (the Blade page's "Components"): the name
#: is what follows ``x-``, letters, digits and ``_ - . :`` (``forms.input``,
#: ``mail::message``)
_COMPONENT_TAG_RE = re.compile(r"<x-([\w\-.:]+)")
#: Where Laravel looks for a component's class, by its name's segments
_COMPONENT_CLASS_ROOT = "app/View/Components"
#: Every directive the tables give a meaning
_KNOWN = frozenset(_NAMED | _FLOW_OPENS.keys() | _FLOW_ARMS.keys() | _CLOSES.keys())


def _uncompiled(content: str) -> list[tuple[int, int]]:
    """The ``[start, end)`` regions of ``content`` Blade compiles no
    directive in, in order. A region whose end marker never comes is none."""
    regions: list[tuple[int, int]] = []
    pos = 0
    while True:
        m = _UNCOMPILED_RE.search(content, pos)
        if m is None:
            return regions
        end_marker = _UNCOMPILED_END.get(m.group(0), "?>")
        end = content.find(end_marker, m.end())
        if end < 0:
            pos = m.end()
            continue
        regions.append((m.start(), end + len(end_marker)))
        pos = end + len(end_marker)


def _arguments(content: str, open_at: int) -> tuple[list[str], int] | None:
    """The top-level comma-separated arguments of the list whose ``(`` is
    at ``open_at``, and the offset after its ``)``; None when it never
    closes. Quoted strings and nested brackets do not end or split it."""
    args: list[str] = []
    depth = 0
    start = open_at + 1
    i = start
    while i < len(content):
        ch = content[i]
        if ch in "'\"":
            close = i + 1
            while close < len(content) and content[close] != ch:
                close += 2 if content[close] == "\\" else 1
            i = close
        elif ch in _PAIRS:
            depth += 1
        elif ch in ")]}":
            if depth == 0:
                if ch == ")":
                    args.append(content[start:i])
                    return args, i + 1
            else:
                depth -= 1
        elif ch == "," and depth == 0:
            args.append(content[start:i])
            start = i + 1
        i += 1
    return None


def _directives(content: str) -> Iterator[tuple[str, list[str] | None, int, int]]:
    """``(name, arguments or None, start, end)`` for each named directive and
    block closer outside the uncompiled regions, in source order.

    Every directive's argument list is consumed whole, as Blade consumes it,
    so an ``@yield`` inside another directive's arguments (a string in
    ``@php($x = '@yield(...)')``) is not a directive. A named directive
    whose argument list never closes is none."""
    regions = _uncompiled(content)
    starts = [start for start, _ in regions]
    pos = 0
    while True:
        m = _DIRECTIVE_RE.search(content, pos)
        if m is None:
            return
        index = bisect.bisect_right(starts, m.start()) - 1
        if index >= 0 and m.start() < regions[index][1]:
            pos = regions[index][1]
            continue
        pos = m.end()
        paren = _ARGS_OPEN_RE.match(content, m.end())
        parsed = _arguments(content, paren.end() - 1) if paren else None
        if parsed is not None:
            pos = parsed[1]
        name = m.group(1)
        if name in _CLOSES:
            yield name, None, m.start(), m.end()
        elif name in _NAMED and parsed is not None:
            yield name, parsed[0], m.start(), parsed[1]
        elif (paren is None) == (parsed is None):
            # A control-flow directive, or another one (a possible opaque
            # block or its closer); one whose argument list never closes is
            # none.
            yield name, parsed[0] if parsed else None, m.start(), pos


#: The kind prefix of an opaque block (:func:`_opaque_name`).
_OPAQUE = "opaque:"


def _is_opaque(kind: str) -> bool:
    """Whether a block of ``kind`` is opaque: the barrier of ``close_block``."""
    return kind.startswith(_OPAQUE)


def _opaque_name(directive: str, start: int, last_at: dict[str, int]) -> str | None:
    """The name ``X`` when ``directive``, at ``start``, opens an OPAQUE block,
    else None: a directive none of the tables knows (a ``Blade::if`` custom
    conditional ``@disk``, ``@push``, ``@once``) whose closer ``@endX``
    appears later in the file; for ``@unlessX``, ``@endX`` (the page's
    ``@unlessdisk ... @enddisk``).

    An opaque block adds no label: the template cannot tell a custom
    conditional from a package's block directive, and an id must not depend
    on that guess. It only keeps the arms and conditional closers inside it
    (``@else``, ``@elsedisk``, ``@endif``) from relabelling or ending the
    blocks outside it, up to its own closer. So the two arms of a custom
    conditional are not told apart (a stated limit). The closer is matched
    by its exact spelling: ``@pushOnce`` closes with ``@endPushOnce`` and is
    no opaque block.
    """
    if directive in _KNOWN or directive.startswith("end"):
        return None
    if last_at.get(f"end{directive}", -1) > start:
        return directive
    rest = directive[len("unless"):] if directive.startswith("unless") else ""
    if rest and last_at.get(f"end{rest}", -1) > start:
        return rest
    return None


def _flow(directive: str, args: list[str] | None) -> tuple[str, bool] | None:
    """``(block kind, is an arm)`` for a control-flow directive, None for
    any other: ``@if(...)`` opens an ``if`` block, ``@else`` starts an arm
    of the innermost one; a bare ``@empty`` is an arm of a ``@forelse``,
    ``@empty(...)`` a conditional."""
    if directive == "empty":
        return ("if", False) if args is not None else ("forelse", True)
    if directive in _FLOW_OPENS:
        return _FLOW_OPENS[directive], False
    if directive in _FLOW_ARMS:
        return _FLOW_ARMS[directive], True
    return None


def _view_names(arg: str) -> list[str]:
    """The view names one include argument holds: a quoted string, or each
    quoted string of an array (``@includeFirst``). A view @each renders from
    raw text (``'raw|No jobs.'``) and an expression name none."""
    text = arg.strip()
    if text.startswith("[") and text.endswith("]"):
        items = _arguments(f"({text[1:-1]})", 0)
        parts = items[0] if items else []
    else:
        parts = [arg]
    names = [m.group(1) for m in map(_NAME_ARG_RE.fullmatch, parts) if m]
    return [name for name in names if not name.startswith("raw|")]


def _template_stand_in(name: str) -> NodeId:
    """The node a reference to the view ``name`` ends on when no file of the
    tree is that view: a dangling 6-part template id, which finalize
    materialises as an external symbol."""
    return make_symbol_id("blade", f"template:{name}", 0, 0, name, "template")


def _tree_file_dst(blade_file: Path, rel_path: str, target: str) -> str | None:
    """The file id of ``target`` (repo-relative) when that file is in the
    analysed tree, through the relative-import probe the component analyzers
    use (``file_reference_dst``), else None."""
    spec = posixpath.relpath(target, posixpath.dirname(rel_path) or ".")
    if not spec.startswith("../"):
        spec = f"./{spec}"
    return file_reference_dst("blade", blade_file, rel_path, spec)


def _view_dst(name: str, blade_file: Path, rel_path: str) -> str:
    """The node an include of the view ``name`` ends on: the file node of
    ``resources/views/<name, dots as slashes>.blade.php`` when it is in the
    tree, else the template stand-in. A package view (``pkg::v``) lives in
    its package, so it ends on the stand-in (an override published under
    ``resources/views/vendor/pkg/`` is not looked up)."""
    found = _tree_file_dst(
        blade_file, rel_path, f"{_VIEWS_ROOT}/{name.replace('.', '/')}.blade.php")
    return found if found is not None else _template_stand_in(name)


def _component_tags(content: str) -> Iterator[tuple[str, int]]:
    """``(name, start)`` of each component tag outside the uncompiled
    regions, in source order. A slot of the enclosing component
    (``<x-slot name="t">``, ``<x-slot:t>``) is no component, and the
    dynamic component's name is an expression (``:component="$c"``)."""
    regions = _uncompiled(content)
    starts = [start for start, _ in regions]
    for m in _COMPONENT_TAG_RE.finditer(content):
        index = bisect.bisect_right(starts, m.start()) - 1
        if index >= 0 and m.start() < regions[index][1]:
            continue
        name = m.group(1)
        if name.partition(":")[0] == "slot" or name == "dynamic-component":
            continue
        yield name, m.start()


def _studly(segment: str) -> str:
    """A name segment as Laravel spells its class: ``profile-card`` and
    ``profile_card`` are ``ProfileCard``."""
    return "".join(word[:1].upper() + word[1:] for word in re.split(r"[-_]", segment))


def _component_dst(name: str, blade_file: Path, rel_path: str) -> tuple[str, bool]:
    """The node the component tag ``<x-name>`` ends on, and whether it is a
    file of the tree. Laravel looks for the component's class first
    (``app/View/Components/<Studly segments>.php``), then its anonymous view
    (``resources/views/components/<name, dots as slashes>.blade.php``, then
    ``.../index.blade.php``); when none is in the tree (a package's
    ``mail::message``), a dangling component id, as a Vue or Svelte tag no
    import names ends on."""
    path = name.replace(".", "/")
    for target in (
        f"{_COMPONENT_CLASS_ROOT}/{'/'.join(map(_studly, name.split('.')))}.php",
        f"{_VIEWS_ROOT}/components/{path}.blade.php",
        f"{_VIEWS_ROOT}/components/{path}/index.blade.php",
    ):
        found = _tree_file_dst(blade_file, rel_path, target)
        if found is not None:
            return found, True
    return make_symbol_id("blade", f"component:{name}", 0, 0, name, "component"), False


def _make_symbol_id(path: str, line: int, name: str, kind: str) -> NodeId:
    # Through the factory: a quoted name may hold ':' (Laravel's
    # ``package::view``), which the name slot folds to '.' so the id parses
    # back into its five slots (ADR-0036 Ruling 1); Symbol.name keeps it.
    return make_symbol_id("blade", path, line, line, name, kind)


def find_blade_files(
    repo_root: Path, max_files: int | None = None
) -> Iterator[Path]:
    """Yield all Blade template files."""
    yield from find_files(repo_root, ["*.blade.php"], max_files=max_files)


@register_analyzer("blade", supports_max_files=True)
def analyze_blade(
    repo_root: Path, max_files: int | None = None
) -> AnalysisResult:
    """Analyze Blade template files for sections, components, and layout inheritance."""
    # WI-higap: create run so Edge constructions can stamp origin_run_id.
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    symbols: list[Symbol] = []
    edges: list[Edge] = []

    for blade_file in find_blade_files(repo_root, max_files=max_files):
        try:
            content = blade_file.read_text(errors="ignore")
        except OSError:  # pragma: no cover
            continue
        # A file whose reading raises is recorded and skipped, not the pass.
        with skipping_failed_file(run, to_relative_path(blade_file, repo_root), "symbols"):
            path_str = str(blade_file)
            rel_path = to_relative_path(blade_file, repo_root)
            # Line starts as str.splitlines counts lines, so lines number as before
            lines = content.splitlines(keepends=True)
            line_starts = [0]
            for text in lines:
                line_starts.append(line_starts[-1] + len(text))

            # Open block sections and components, outermost first: (kind, name);
            # the name is None for one whose name is not a literal.
            open_blocks: list[tuple[str, str | None]] = []

            found = list(_directives(content))
            last_at = {name: start for name, _, start, _ in found}
            for directive, args, start, end in found:
                if directive in _CLOSES:
                    close_block(open_blocks, (_CLOSES[directive],), barrier=_is_opaque)
                    continue
                flow = _flow(directive, args)
                if flow is not None:
                    # A control-flow block is labelled by its arm's keyword
                    # only, never its condition (decision C1's rule).
                    if flow[1]:
                        close_block(open_blocks, (flow[0],), arm=f"@{directive}",
                                    barrier=_is_opaque)
                    else:
                        open_blocks.append((flow[0], f"@{directive}"))
                    continue
                opaque = _opaque_name(directive, start, last_at)
                if opaque is not None:
                    open_blocks.append((_OPAQUE + opaque, None))
                    continue
                if directive.startswith("end") and directive not in _KNOWN:
                    close_block(open_blocks, (_OPAQUE + directive[len("end"):],))
                    continue
                index = bisect.bisect_right(line_starts, start) - 1
                line_num = index + 1
                if directive in _INCLUDES and args is not None:
                    # An include is no symbol and opens no scope: one edge per
                    # view it names, as Twig's ``include`` (WI-tadam).
                    for position in _INCLUDES[directive]:
                        for view in _view_names(args[position]) if position < len(args) else []:
                            edges.append(Edge.create(
                                src=make_file_id("blade", path_str),
                                dst=_view_dst(view, blade_file, rel_path),
                                edge_type="includes",
                                line=line_num,
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                                evidence_type="include",
                                meta={"template": view, "ref_construct": "template"},
                            ))
                    continue
                if directive not in _NAMED or args is None:
                    continue
                named = _NAME_ARG_RE.fullmatch(args[0])
                name = named.group(1) if named else None
                if directive == "section" and len(args) > 1:
                    continue  # @section('t', 'v') is inline: no symbol, no block
                if name is None:
                    if directive in ("section", "component"):
                        open_blocks.append((directive, None))
                    continue
                if directive == "extends":
                    # ADR-0027 Cluster E sub-case (b) shape 3 (audit-findings
                    # 0010, WI-kunag): drop the per-extends Symbol and emit a
                    # companion ``extends`` Edge so the layout-inheritance
                    # relationship keeps representation. src is the blade file
                    # id; dst is a 6-part dangling id (Blade @extends always
                    # references an external template by name, no local
                    # registry of layouts at this analyzer scope).
                    edges.append(Edge.create(
                        src=make_file_id("blade", path_str),
                        dst=_template_stand_in(name),
                        edge_type="extends",
                        line=line_num,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="extends",
                        meta={"template": name, "ref_construct": "template"},
                    ))
                    continue
                line_end = line_starts[index] + len(lines[index].rstrip("\r\n"))
                symbols.append(Symbol(
                    id=_make_symbol_id(path_str, line_num, name, directive),
                    stable_id=scoped_stable_id(
                        kind=directive, lang="blade", path=rel_path, name=name,
                        scope=[block for _, block in open_blocks if block is not None],
                    ),
                    name=name,
                    kind=directive,
                    language="blade",
                    path=path_str,
                    # A span stays on its directive's line (the node id names one)
                    span=Span(start_line=line_num, end_line=line_num,
                              start_col=start - line_starts[index],
                              end_col=min(end, line_end) - line_starts[index]),
                    origin=PASS_ID,
                    origin_run_id="",
                ))
                if directive in ("section", "component"):
                    open_blocks.append((directive, name))

            # A component tag is no symbol and opens no scope: one ``imports``
            # edge per tag, the shape of a Vue, Svelte or Astro component tag
            # (WI-tadam).
            for name, start in _component_tags(content):
                dst, in_tree = _component_dst(name, blade_file, rel_path)
                edges.append(Edge.create(
                    src=make_file_id("blade", path_str),
                    dst=dst,
                    edge_type="imports",
                    line=bisect.bisect_right(line_starts, start),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="import",
                    is_resolved=in_tree,
                    meta={"source_path": rel_path, "component_name": f"x-{name}"},
                ))

    return AnalysisResult(symbols=symbols, edges=edges, usage_contexts=[], run=run)
