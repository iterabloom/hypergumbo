# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: Angular template bindings to the members of their component.

``<button (click)="repurposeSchleem()">`` is often the only caller of a
component's method, and it stands in an HTML file (or in a string of the
decorator) that the JS/TS analyzer does not read as code. Without the edge the
method reads as dead, and a slice ends before the button that starts it.

How it works
------------
1. A component is a class under ``@Component``, which the graph files as a
   call into ``@angular/core`` (Vue's class components and Stencil have a
   ``Component`` of their own).
2. Its template is stated, never searched for: ``templateUrl``, a path from
   the component's own directory, or the string of ``template``. The HTML file
   has to be in the graph. Two components may name one file.
3. ``_angular_template`` reads the template's bindings, and of each the names
   that are the component's: those the template does not bind itself.
4. Each name is looked up among the members the class ``contains``, then up its
   ``extends`` edges, nearest class first. A name no class of the graph
   declares (a base class from a package) gives no edge.

What it emits
-------------
- A ``directive`` node for each binding that reaches a member
  (``button:(click)``, ``div:*ngIf``, ``span:{{}}``, ``@if``), as the Vue
  analyzer has for Vue's, held by its HTML file, or by the class for an inline
  template. A binding that reaches none has no node: a template is mostly
  reads of fields.
- ``dispatches_to`` from the component to the binding: Angular runs a
  component's template, and no call says so. Through it a binding is reached
  when its component is, and its handler with it.
- ``calls`` from the binding to what it calls: a method, or a field that holds
  a function or a signal, as the JS/TS analyzer has for ``this.field()``.
- ``references`` from the binding to a method it hands over uncalled
  (``trackBy: byId``, ``[compareWith]="equals"``) and to a getter it reads,
  whose body runs. A field that is read is left out: it runs nothing, and a
  template reads several for each method it calls.
- ``references`` from the component to its HTML file
  (``ref_construct="view_render"``), and from what holds the template to the
  component of each child element (``<app-vat>``,
  ``ref_construct="template_element"``) whose selector is that tag and is one
  component's only.
- ``event_publishes`` from the code of a child component that runs
  ``this.saved.emit()`` to the ``(saved)`` binding of its parent, where
  ``saved`` is an ``@Output()`` of the child and one template alone hears it.
  Which parent of several runs depends on the instance that emits, and edges
  to all of them would lead from one page, through a shared table, to the
  handlers of every other page.

The receiver is the component itself, so ``resolved_by`` is ``own_type``: the
template is the component's code, and the implicit receiver its instance.

What gives no edge
------------------
``service.save()`` and ``item.save()``: whose ``save`` it is takes the
declared type of a field or of a collection's element. A ``templateUrl`` or a
``template`` that is not one plain string, and a file that is not HTML
(``.svg``). A member the class declares twice. A selector that is not a tag
name (``[appVat]``, ``.vat``). An output made with ``output()`` or declared
under another name. ``@HostListener`` and a decorator's ``host``, which are
bindings outside any template.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from collections.abc import Iterator
from typing import Any, Final, NamedTuple

from .. import resolved_by
from ..analyze.base import distinguish_same_line_ids, make_symbol_id
from ..analyze.file_records import is_file_pseudo_symbol
from ..ir import (
    PASS_VERSION,
    AnalysisRun,
    Edge,
    Span,
    Symbol,
    callee_tokens,
    make_pass_id,
    target_module_slot,
)
from ..member_names import member_owner, member_short_name
from ..overload_arity import pass_minted_stable_id
from ..pass_silence import silence_reason_for_candidates
from ..taxonomy import JS_TS_LANGUAGES
from ._angular_template import EVENT, Binding, Template, read_template
from ._text_filters import read_masked_source, read_source_text
from .http import _after_js_literal, _next_at_level
from .method_call_recovery import parse_unresolved_name
from .registry import LinkerActivation, LinkerContext, LinkerResult, register_linker

PASS_ID = make_pass_id("angular-template-linker")

_ANGULAR: Final = "@angular/core"

#: The kinds of a class's own members. A function an object literal holds in
#: the class's body is named like one and is none.
_MEMBER_KINDS: Final = frozenset({"method", "getter", "setter", "field"})
#: What a call in a template may run, and what a read of it may.
_CALLED_KINDS: Final = frozenset({"method", "field"})
_READ_KINDS: Final = frozenset({"method", "getter"})

_PROPERTY: Final = re.compile(r"""\s*(?:(['"]?)(?P<key>\w+)\1\s*:\s*|(?P<spread>\.\.\.))""")
#: ``Component({``, from the decorator's name.
_DECORATOR: Final = re.compile(r"[\w$]+\s*\(\s*\{")
_ESCAPE: Final = re.compile(r"\\(.)", re.DOTALL)
#: Between two selectors of a list, and not inside a ``:not(a, b)``.
_SELECTOR_COMMA: Final = re.compile(r",(?![^(]*\))")
#: The output an ``emit`` is called on, read back from the method's name.
_RECEIVER_SPAN: Final = 200
_EMITTER: Final = re.compile(r"(?<![\w$.])this\s*\.\s*([\w$]+)\s*[?!]?\.\s*\Z")


class _Component(NamedTuple):
    """A component class, and the values its decorator states."""

    symbol: Symbol
    #: The masked text of the class's file.
    text: str
    #: Where each property's value begins and ends in ``text``.
    values: dict[str, tuple[int, int]]

    def string(self, key: str) -> tuple[int, str] | None:
        """Where the text of a property begins, and the text, when its value
        is one plain string. An escape is read, each in as many characters as
        it is written in, so that positions hold."""
        begin, end = self.values.get(key, (0, 0))
        opener = self.text[begin:end][:1]
        if opener not in {"'", '"', "`"}:
            return None
        closed = _after_js_literal(self.text, begin, end)
        written = self.text[begin + 1:closed - 1]
        if closed < 0 or self.text[closed:end].strip() or (opener == "`" and "${" in written):
            return None
        return begin + 1, _ESCAPE.sub(
            lambda found: " " + (found[1] if found[1] in "'\"`\n" else " "), written)

    def emitted(self, line: int, column: int) -> str:
        """The field whose ``emit`` is called at a position, ``""`` for
        another receiver. The column counts bytes, as a callee token's does."""
        at = _offset(self.text, line, column)
        receiver = _EMITTER.search(self.text[max(0, at - _RECEIVER_SPAN):at])
        return receiver[1] if receiver else ""


class _Source(NamedTuple):
    """One template: where it stands, what it holds and whose it is."""

    #: The node that holds it: its HTML file, or the class it is written in.
    holder: Symbol
    #: The text of the file, and where the template begins in it.
    text: str
    begin: int
    template: Template
    owners: list[Symbol]

    def line(self, at: int) -> int:
        """The line of the file a place of the template is on."""
        return self.text.count("\n", 0, self.begin + at) + 1

    def column(self, at: int) -> int:
        return self.begin + at - self.text.rfind("\n", 0, self.begin + at) - 1


class _Reach(NamedTuple):
    """A member a binding reaches, on one component of the template."""

    owner: Symbol
    member: Symbol
    called: bool
    line: int
    #: The ``extends`` edges followed to the class that declares it.
    followed: list[str]


def _decorator_values(text: str, at: int) -> dict[str, tuple[int, int]]:
    """The properties of the object literal whose ``{`` is at ``at``: where
    the value of each begins and ends. What a spread may have written over is
    left out, and so is every property when the literal does not close."""
    values: dict[str, tuple[int, int]] = {}
    begin = at + 1
    while (stop := _next_at_level(text, begin, len(text))) >= 0 and text[stop] in ",}":
        stated = _PROPERTY.match(text, begin, stop)
        if stated and stated["spread"]:
            values.clear()
        elif stated:
            values[stated["key"]] = (stated.end(), stop)
        if text[stop] == "}":
            return values
        begin = stop + 1
    return {}


def _first_line(symbol: Symbol) -> int:
    return symbol.span.start_line if symbol.span else 1


def _encloses(outer: Symbol, inner: Symbol) -> bool:
    return bool(outer.span and inner.span and outer.span.encloses(inner.span))


def _offset(text: str, line: int, column: int) -> int:
    """The index of a place the graph states, whose column counts bytes."""
    lines = text.split("\n", line)
    before = lines[line - 1].encode()[:column] if line <= len(lines) else b""
    return sum(len(above) + 1 for above in lines[:line - 1]) + len(before.decode("utf-8", "ignore"))


def _components(ctx: LinkerContext) -> Iterator[_Component]:
    """Every component of the graph. A ``@Component`` is a call the graph
    files under ``@angular/core``, with its place; the class it is on is the
    first one after it."""
    by_id: dict[str, Symbol] = {}
    decorated: dict[str, list[Symbol]] = defaultdict(list)
    for symbol in ctx.symbols:
        by_id[symbol.id] = symbol
        if symbol.kind == "class" and symbol.language in JS_TS_LANGUAGES:
            if (symbol.meta or {}).get("decorators"):
                decorated[symbol.path].append(symbol)
    placed: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for edge in ctx.edges:
        if (
            edge.edge_type == "calls" and not edge.is_resolved
            and parse_unresolved_name(edge.dst) == "Component"
            and target_module_slot(edge.dst, edge.dst_ref) == _ANGULAR
            and edge.src in by_id
        ):
            placed[by_id[edge.src].path].extend(callee_tokens(edge) or ())
    for path, places in placed.items():
        text = read_masked_source(ctx.repo_root / path)
        begins = sorted(
            (found.start(), symbol) for symbol in decorated[path]
            if (found := re.compile(rf"\bclass\s+{re.escape(symbol.name)}\b").search(
                text, _offset(text, _first_line(symbol), 0))))
        for line, column in places:
            at = _offset(text, line, column)
            written = _DECORATOR.match(text, at)
            on = next((symbol for begin, symbol in begins if begin > at), None)
            if written and on is not None:
                yield _Component(on, text, _decorator_values(text, written.end() - 1))


class _Members:
    """What each class declares, and the one class it extends."""

    def __init__(self, ctx: LinkerContext) -> None:
        self.by_id: dict[str, Symbol] = {symbol.id: symbol for symbol in ctx.symbols}
        self._own: dict[str, dict[str, list[Symbol]]] = defaultdict(lambda: defaultdict(list))
        self._bases: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for edge in ctx.edges:
            if edge.edge_type == "extends":
                self._bases[edge.src].append((edge.dst, edge.id))
            elif edge.edge_type == "contains":
                owner, member = self.by_id.get(edge.src), self.by_id.get(edge.dst)
                if (
                    owner is not None and member is not None
                    and member.kind in _MEMBER_KINDS
                    and member_owner(member.name) == owner.name
                ):
                    self._own[owner.id][member_short_name(member.name)].append(member)

    def own(self, class_id: str) -> dict[str, list[Symbol]]:
        return self._own.get(class_id, {})

    def named(self, class_id: str, name: str) -> tuple[list[Symbol], list[str]]:
        """The members of a name that an instance has: the nearest class's
        that declares it, and the ``extends`` edges followed to it."""
        followed: list[str] = []
        seen: set[str] = set()
        while class_id not in seen:
            seen.add(class_id)
            if name in self.own(class_id):
                return self._own[class_id][name], followed
            bases = self._bases.get(class_id, [])
            if len(bases) != 1:
                break
            class_id, edge_id = bases[0]
            followed.append(edge_id)
        return [], followed


class _Linking:
    """One run of the linker over a graph that has components."""

    def __init__(self, ctx: LinkerContext, run: AnalysisRun, components: list[_Component]) -> None:
        self.root = ctx.repo_root
        self.graph_edges = ctx.edges
        self.run = run
        self.components = components
        self.symbols: list[Symbol] = []
        self.edges: list[Edge] = []
        self.members = _Members(ctx)
        self.html = {
            symbol.path: symbol for symbol in ctx.symbols
            if symbol.language == "html" and is_file_pseudo_symbol(symbol)}
        self.by_tag = self._by_tag()
        #: The bindings on a child component's element that hear an output of
        #: the child, by the child and the output's name, then by template.
        self.listeners: dict[tuple[str, str], dict[str, list[Symbol]]] = defaultdict(
            lambda: defaultdict(list))

    def _by_tag(self) -> dict[str, Symbol]:
        """The component of each tag that is one component's only. A selector
        that is more than a tag (``[appVat]``) is no element's tag, so it
        finds nothing."""
        claims: dict[str, list[Symbol]] = defaultdict(list)
        for component in self.components:
            _, selector = component.string("selector") or (0, "")
            for tag in _SELECTOR_COMMA.split(selector):
                claims[tag.strip()].append(component.symbol)
        return {tag: claimed[0] for tag, claimed in claims.items() if len(claimed) == 1}

    def link(self) -> None:
        for source in self._sources():
            self._link_bindings(source)
            self._link_children(source)
        self._link_emitters()

    def _sources(self) -> list[_Source]:
        """The templates the components state, each once."""
        found: dict[str, _Source] = {}
        for component in self.components:
            symbol = component.symbol
            url, inline = component.string("templateUrl"), component.string("template")
            if url is not None:
                directory = posixpath.dirname(symbol.path)
                holder = self.html.get(posixpath.normpath(posixpath.join(directory, url[1])))
                if holder is None:
                    continue
                if holder.id not in found:
                    text = read_source_text(self.root / holder.path, errors="replace")
                    found[holder.id] = _Source(holder, text, 0, read_template(text), [])
                found[holder.id].owners.append(symbol)
                self._add(symbol, holder, "references", component.text.count("\n", 0, url[0]) + 1,
                          "ast_decorator", construct="view_render")
            elif inline is not None:
                begin, text = inline
                found[symbol.id] = _Source(
                    symbol, component.text, begin, read_template(text), [symbol])
        return list(found.values())

    def _add(
        self, src: Symbol, dst: Symbol, edge_type: str, line: int, evidence: str,
        consumed: tuple[str, ...] = (), *, construct: str = "",
    ) -> None:
        """One edge. ``consumed`` is what it was derived from, where that is
        not its two ends: a node this linker mints is no evidence. An edge
        says which construct it reads, or else that the framework runs it;
        that a template holds a binding is neither."""
        meta: dict[str, Any] = {}
        if construct:
            meta = {"ref_construct": construct}
        elif edge_type != "contains":
            meta = {"framework_dispatch": "angular_template", "mechanism": "template"}
        self.edges.append(Edge.create(
            src=src.id, dst=dst.id, edge_type=edge_type, line=line, origin=PASS_ID,
            origin_run_id=self.run.execution_id, evidence_type=evidence, meta=meta,
            derived_from=list(consumed or (src.id, dst.id)),
            resolved_by=resolved_by.OWN_TYPE if edge_type == "calls" else None,
        ))

    def _link_bindings(self, source: _Source) -> None:
        reached = [
            (self._directive(source, binding), binding, reaches)
            for binding in source.template.bindings
            if (reaches := self._reaches(source, binding))]
        # Two on one line with one name are two nodes; so before any edge.
        distinguish_same_line_ids([directive for directive, _, _ in reached])
        holder = source.holder
        for directive, binding, reaches in reached:
            self.symbols.append(directive)
            line = _first_line(directive)
            self._add(holder, directive, "contains", line, "span_overlap", (holder.id,))
            for owner in {reach.owner.id: reach.owner for reach in reaches}.values():
                self._add(owner, directive, "dispatches_to", _first_line(owner),
                          "ast_decorator", (owner.id,))
            for reach in reaches:
                self._add(
                    directive, reach.member, "calls" if reach.called else "references",
                    reach.line, "ast_call" if reach.called else "ast_ref",
                    (reach.owner.id, reach.member.id, *reach.followed))
            child = self.by_tag.get(binding.element)
            if child is not None and binding.form == EVENT:
                output = binding.name.partition(":")[2].strip("()")
                self.listeners[child.id, output][holder.id].append(directive)

    def _reaches(self, source: _Source, binding: Binding) -> list[_Reach]:
        """The members a binding calls or holds, each once per component."""
        found: dict[tuple[str, str, bool], _Reach] = {}
        for owner in source.owners:
            for use in binding.uses:
                declared, followed = self.members.named(owner.id, use.name)
                kinds = _CALLED_KINDS if use.called else _READ_KINDS
                members = [member for member in declared if member.kind in kinds]
                if len(members) == 1:
                    found.setdefault((owner.id, members[0].id, use.called), _Reach(
                        owner, members[0], use.called, source.line(0) + use.line - 1, followed))
        return list(found.values())

    def _directive(self, source: _Source, binding: Binding) -> Symbol:
        """The node of a binding."""
        path = source.holder.path
        span = Span(
            start_line=source.line(binding.begin), end_line=source.line(binding.end),
            start_col=source.column(binding.begin), end_col=source.column(binding.end))
        written = " ".join(binding.expression.split())
        return Symbol(
            id=make_symbol_id(
                "html", path, span.start_line, span.end_line, binding.name, "directive"),
            stable_id=pass_minted_stable_id(
                owner=PASS_ID, kind="directive", lang="html", path=path,
                name=binding.name, scope=(written,)),
            name=binding.name, kind="directive", language="html", path=path, span=span,
            origin=PASS_ID, origin_run_id=self.run.execution_id,
            meta={"element": binding.element, "directive_type": binding.form,
                  "handler_expression": written},
        )

    def _link_children(self, source: _Source) -> None:
        """A template to the components its elements are."""
        first_use: dict[str, int] = {}
        for element in source.template.elements:
            first_use.setdefault(element.tag, source.line(0) + element.line - 1)
        for tag, line in first_use.items():
            child = self.by_tag.get(tag)
            if child is not None:
                self._add(source.holder, child, "references", line, "ast_ref",
                          construct="template_element")

    def _link_emitters(self) -> None:
        """The code that runs ``this.saved.emit()`` to the bindings that hear
        it. Who calls an ``emit``, and where, is what the graph states."""
        heard: dict[str, list[_Component]] = defaultdict(list)
        for component in self.components:
            if any(component.symbol.id == child for child, _ in self.listeners):
                heard[component.symbol.path].append(component)
        for edge in self.graph_edges:
            caller = self.members.by_id.get(edge.src)
            if caller is None or (edge.meta or {}).get("callee_name") != "emit":
                continue
            for component in heard.get(caller.path, ()):
                if _encloses(component.symbol, caller):
                    for line, column in callee_tokens(edge) or ():
                        self._link_emit(edge, caller, component, line, column)

    def _link_emit(
        self, edge: Edge, caller: Symbol, component: _Component, line: int, column: int,
    ) -> None:
        output = component.emitted(line, column)
        declared, _ = self.members.named(component.symbol.id, output)
        if not any(_is_output(field) for field in declared):
            return
        templates = list(self.listeners.get((component.symbol.id, output), {}).values())
        for binding in templates[0] if len(templates) == 1 else ():
            self._add(caller, binding, "event_publishes", line, "ast_call",
                      (caller.id, edge.id, component.symbol.id))


def _is_output(symbol: Symbol) -> bool:
    """Whether a field is an ``@Output()`` heard under its own name."""
    return any(
        decorator.get("name") == "Output" and not decorator.get("args")
        for decorator in (symbol.meta or {}).get("decorators") or ())


@register_linker(
    "angular-template-linker",
    # After inheritance (15), whose edges it follows, and after the Vue
    # template linker (26), which reads every ``directive`` node there is.
    priority=27,
    description="Angular template bindings to the members of their component",
    # Always on, and gated by its data: it needs a class under a ``Component``
    # imported from ``@angular/core``, and returns at once when there is none.
    # A workspace may keep its manifest outside the tree that is surveyed.
    activation=LinkerActivation(always=True),
    # CNF: the component classes are the JS/TS analyzer's. An inline template
    # needs no HTML file, so the HTML analyzer is no clause of its own.
    depends_on=[["javascript"]],
)
def link_angular_templates(ctx: LinkerContext) -> LinkerResult:
    """Join each Angular template to the members of its component."""
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    components = list(_components(ctx))
    run.silence_reason = silence_reason_for_candidates(components)
    if not components:
        return LinkerResult(symbols=[], edges=[], run=run)
    linking = _Linking(ctx, run, components)
    linking.link()
    return LinkerResult(symbols=linking.symbols, edges=linking.edges, run=run)
