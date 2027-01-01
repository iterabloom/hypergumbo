# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_angular_template.py
"""What an Angular template calls on its component, and what it does not.

Each case is a stretch of template and the names read from it: ``f()`` for one
it calls, ``f`` for one it holds. A name the template binds itself is not the
component's while it is in scope, and is again once it is not.
"""
from __future__ import annotations

import time

import pytest

from hypergumbo_core.linkers._angular_template import read_template


def _names(template: str) -> list[str]:
    return [
        f"{use.name}()" if use.called else use.name
        for binding in read_template(template).bindings for use in binding.uses]


@pytest.mark.parametrize(("template", "names"), [
    # Events: one call, several, an assignment, ``$event``.
    ('<b (click)="save()">', ["save()"]),
    ("<b (click)='save()'>", ["save()"]),
    ("<b (click)=save()>", ["save()"]),
    ('<b (click)="save($event); close()">', ["save()", "close()"]),
    ('<b (click)="open = !open">', ["open", "open"]),
    ('<b (click)="$event.stop(); $any(x).y()">', ["x"]),
    ('<b (click)="ok && save()">', ["ok", "save()"]),
    ('<b (click)>', []),
    # A call on anything else is not the component's.
    ('<b (click)="service.save()">', ["service"]),
    ('<b (click)="service?.save()">', ["service"]),
    ('<b (click)="this.save()">', ["save()"]),
    ('<b (click)="a.this.save()">', ["a"]),
    ('<b [x]="call!(1) + maybe?.(2) + plain!.y">', ["call()", "maybe()", "plain"]),
    # Properties, two-way bindings, interpolation.
    ('<b [x]="f()" [(y)]="z" title="a {{ g() }} {{ h() }}" id="f()">',
     ["f()", "z", "g()", "h()"]),
    ("<b>{{ f(g(x)) }}</b>", ["f()", "g()", "x"]),
    # A pipe's name is no member; its argument may be.
    ("{{ x | date: fmt() | upper }}", ["x", "fmt()"]),
    ("{{ a || b() }}", ["a", "b()"]),
    # Keys of an object are names of its own, its values are not.
    ("{{ {f: g(), h} }}", ["g()", "h"]),
    ("{{ {f: g([1]), h: i()} }}", ["g()", "i()"]),
    ("{{ f({h: 1}, c ? a : b) }}", ["f()", "c", "a", "b"]),
    ("{{ a, b: c }}", ["a", "b", "c"]),
    ("{{ c ? f : g() }}", ["c", "f", "g()"]),
    ("{{ [x, c ? a : b] }}", ["x", "c", "a", "b"]),
    # Strings, and the code in a template literal.
    ("""{{ f('g()') + "h()" + `i() ${j()}` }}""", ["f()", "j()"]),
    ("""<b (x)="f(&quot;g()&quot;)">""", ["f()"]),
    ("{{ typeof f() }}{{ !(true) }}", ["f()"]),
    # Not read: an arrow function, a quote with no end, a slot with none.
    ('<b [x]="list.map(v => v())">', []),
    ("""{{ f() + ' }}""", []),
    ("{{ f()", []),
    # Comments, scripts, styles and ngNonBindable hold no template.
    ("<!-- {{ f() }} --><script>{{ f() }}</script><style>{{ f() }}</style>{{ g() }}", ["g()"]),
    ("<p ngNonBindable (x)='f()'>{{ f() }}<b>{{ f() }}</b></p>{{ g() }}", ["g()"]),
    ("<!-- {{ f() }}", []),
    ("<script>{{ f() }}", []),
])
def test_expressions(template: str, names: list[str]) -> None:
    assert _names(template) == names


@pytest.mark.parametrize(("template", "names"), [
    # A reference binds in its view: before its element, and not outside it.
    ("{{ r() }}<b #r></b>{{ r() }}", []),
    ("{{ r() }}<p *ngIf='c'><b #r='x'></b>{{ r() }}</p>", ["r()", "c"]),
    # ``*ngFor`` binds on its element and inside; its list is read outside.
    ("<p *ngFor='let r of r()' (x)='r()'>{{ r() }}</p>{{ r() }}", ["r()", "r()"]),
    ("<p *ngFor='let a of f() | async as all; trackBy: byId; let i = index; last as z'>"
     "{{ a() }}{{ all() }}{{ i() }}{{ z() }}{{ index() }}{{ last() }}</p>",
     ["f()", "byId", "index()", "last()"]),
    ("<p *ngFor='let a; of: f(); trackBy byId'></p>", ["f()", "byId"]),
    ("<p *ngFor='let a of f(a, b) let i = index'>{{ i() }}</p>", ["f()", "a", "b"]),
    ("<p *ngIf='user() as u; else other'>{{ u() }}</p><ng-template #other></ng-template>",
     ["user()"]),
    ("<p *ngIf='u as v'></p>", ["u"]),
    # ``let-`` binds in the content of an ng-template, not on its own tag.
    ("<ng-template let-row [x]='row()'>{{ row() }}</ng-template>{{ row() }}", ["row()", "row()"]),
    # Blocks.
    ("@for (r of r(); track id(r); let i = $index, e = $even) {{{ r() }}{{ i() }}{{ e() }}"
     "{{ $index }}} @empty {{{ r() }}}", ["r()", "id()", "r()"]),
    ("@if (a(); as x) {{{ x() }}} @else if (b()) {{{ x() }}} @else {{{ c() }}}",
     ["a()", "b()", "x()", "c()"]),
    ("@switch (f()) {@case (g(')')) {{{ h() }}} @default {{{ i() }}}}",
     ["f()", "g()", "h()", "i()"]),
    ("@defer (on viewport; when ready()) {{{ a() }}} @placeholder {{{ b() }}}",
     ["ready()", "a()", "b()"]),
    ("@let x = f(); {{ x() }}<b>{{ x() }}</b>", ["f()"]),
    ("@let x = f()", ["f()"]),
    # An element left open ends with its block, and a stray close ends nothing.
    ("@if (c) {<li *ngIf='d as x'>{{ x() }}} {{ x() }}", ["c", "d", "x()"]),
    ("@if (c; as x) {</p>{{ x() }}}", ["c"]),
    ("</p>}{{ f() }}", ["f()"]),
    # An element with no content does not hold what follows it.
    ("<input *ngIf='c as x'>{{ x() }}<app-a *ngIf='c as x'/>{{ x() }}", ["c", "x()", "c", "x()"]),
    # An ICU message: its cases' interpolations, and its braces close.
    ("@if (c; as x) {{n, plural, =1 {{{ f() }} one} other {many}}{{ x() }}}{{ x() }}",
     ["c", "f()", "x()"]),
    ("<pre>{</pre>{{ f() }}", ["f()"]),
    # No block: no body, no end, a mail address.
    ("@if (f()) no body {{ g() }}", ["f()", "g()"]),
    ("@if (f( {{ g() }}", ["g()"]),
    ("me@iffy.org {{ g() }}", ["g()"]),
])
def test_names_the_template_binds(template: str, names: list[str]) -> None:
    assert _names(template) == names


def test_a_binding_says_what_and_where_it_is() -> None:
    template = '<app-a\n  [x]="a &&\n  f()"\n  (y)="g()"></app-a>\n<p *ngIf="h()">{{ i() }}</p>{{ j() }}@if (k()) {}'
    read = read_template(template)
    assert [(b.form, b.element, b.name) for b in read.bindings] == [
        ("property", "app-a", "app-a:[x]"), ("event", "app-a", "app-a:(y)"),
        ("structural", "p", "p:*ngIf"), ("interpolation", "p", "p:{{}}"),
        ("interpolation", "template", "template:{{}}"), ("block", "", "@if"),
    ]
    first = read.bindings[0]
    assert template[first.begin:first.end] == '[x]="a &&\n  f()"'
    assert [(use.name, use.line) for use in first.uses] == [("a", 2), ("f", 3)]
    assert [(element.tag, element.line) for element in read.elements] == [("app-a", 1), ("p", 5)]


def test_the_parts_of_one_block_are_one_binding() -> None:
    (binding,) = read_template("@for (r of all(); track id(r)) {}").bindings
    assert [use.name for use in binding.uses] == ["all", "id"]


def test_a_large_template_is_read_in_linear_time() -> None:
    row = '<li *ngFor="let a of f()" (click)="g(a); a.b()">{{ h(a) | p: q() }}</li>\n'
    start = time.perf_counter()
    small = len(read_template(row * 500).bindings)
    middle = time.perf_counter()
    large = len(read_template(row * 4_000).bindings)
    assert (small, large) == (1_500, 12_000)
    assert time.perf_counter() - middle < 40 * (middle - start)
