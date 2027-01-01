# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/angular_template.py
"""An Angular template's bindings reach the members of their own component.

One workspace holds every form and is surveyed once with the real analyzers.
Two components declare ``repurposeSchleem``, and each has a button that calls
it: a button's owner is the component whose decorator states the template, so
each reaches its own, and the slices from one never enter the other.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_core.linkers.angular_template import PASS_ID, _decorator_values, link_angular_templates
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.slice import SliceQuery, slice_graph

_APP = {
    "package.json": '{"name": "plumbus", "dependencies": {"@angular/core": "17"}}',
    "app/schleem.service.ts": '''\
import { Injectable } from '@angular/core';
import { HttpClient } from '@angular/common/http';
@Injectable({ providedIn: 'root' })
export class SchleemService {
  constructor(private http: HttpClient) {}
  repurpose(id: string) { return this.http.post(`/api/schleems/${id}/repurpose`, {}); }
}
''',
    "app/press.component.ts": '''\
import { Component } from '@angular/core';
import { SchleemService } from './schleem.service';
@Component({ selector: 'app-press', templateUrl: './press.component.html' })
export class PressComponent {
  constructor(private schleems: SchleemService) {}
  repurposeSchleem() { this.schleems.repurpose('7').subscribe(); }
  onSaved(what: string) {}
  onRenamed() {}
  onPlain() {}
  onOther() {}
}
''',
    "app/press.component.html": '''\
<button (click)="repurposeSchleem()">Repurpose</button>
<app-vat (saved)="onSaved($event)" (renamed)="onRenamed()" (plain)="onPlain()" (other)="onOther()"></app-vat>
''',
    "app/vat.component.ts": '''\
import { Component, EventEmitter, Output } from '@angular/core';
@Component({
  selector: 'app-vat',
  template: `<button (click)="repurposeSchleem()">Drain</button>`,
})
export class VatComponent {
  @Output() saved = new EventEmitter<string>();
  @Output('renamed') other = new EventEmitter<string>();
  @Output() unheard = new EventEmitter<string>();
  plain = new EventEmitter<string>();
  helper = { emit() {} };
  repurposeSchleem() { const né = 'é'; this.saved.emit('vat'); }
  aliased() { this.other.emit('x'); }
  silent() { this.unheard.emit('x'); }
  undecorated() { this.plain.emit('x'); }
  elsewhere(saved: any) { saved.emit('x'); }
}
''',
    # Members: inherited, overridden, held, read, doubled, missing.
    "app/base.ts": '''\
export class Base {
  inherited() {}
  overridden() {}
  get size() { return 1; }
}
export class Loop extends Loop { }
''',
    "app/members.component.ts": '''\
import { Component } from '@angular/core';
import { Base } from './base';
@Component({ selector: 'app-members', templateUrl: 'members.component.html' })
export class MembersComponent extends Base {
  field = 1;
  handler = () => 2;
  service: any;
  overridden() {}
  get total() { return 2; }
  held(x: any) { return x; }
  save() {}
  item() {}
  twice() { return 1; }
  twice() { return 2; }
}
export function stray() {}
''',
    "app/members.component.html": '''\
<p (a)="inherited()"></p>
<p (b)="overridden()"></p>
<p [c]="size + total"></p>
<p [d]="held"></p>
<p [e]="field"></p>
<p (f)="handler()"></p>
<p (g)="service.save()"></p>
<p (h)="missing()"></p>
<p (i)="twice()"></p>
<p (j)="stray()"></p>
<p *ngFor="let item of field" (k)="item()"></p>
<p (l)="item()"></p>
<p (m)="save()"></p><p (m)="save()"></p>
<p (n)="save(held); save()"></p>
''',
    # One template, two owners.
    "app/shared.html": '<b (click)="go()">{{ only() }}</b>\n',
    "app/shared.ts": '''\
import { Component as Ng } from '@angular/core';
import { Component } from '@angular/core';
@Component({ templateUrl: './shared.html' })
export class FirstShared { go() {} only() {} }
@Component({ templateUrl: './shared.html' })
export class SecondShared { go() {} }
''',
    # No owner, or none that is stated.
    "app/orphan.html": '<b (click)="lonely()"></b>\n',
    "app/orphan.ts": "export class Orphan { lonely() {} }\n",
    "app/other.ts": '''\
import { Component } from 'elsewhere';
@Component({ template: `<b (click)="foreign()"></b>` })
export class Foreign { foreign() {} }
''',
    "app/unstated.ts": '''\
import { Component } from '@angular/core';
const url = './shared.html';
const rest = {};
@Component({ templateUrl: url })
export class ByName { go() {} }
@Component({ templateUrl: './gone.html' })
export class Gone { go() {} }
@Component({ template: `<b (click)="go()">${url}</b>` })
export class Filled { go() {} }
@Component({ template: '<b (click)="go()"></b>', ...rest })
export class Spread { go() {} }
@Component({ template: '<b (click)="go()"></b>' + url })
export class Joined { go() {} }
@Component(rest)
export class Passed { go() {} }
@Component({ selector: 'app-bare' })
export class Bare { go() {} }
''',
    # An escaped quote, and a place after text that is not ASCII.
    "app/escaped.ts": '''\
import { Component } from '@angular/core';
const né = 'é'; @Component({ ...né, 'template': '<i title="\\'"></i><b (click)="pick(\\'a\\')"></b>', })
export class Escaped { pick(x: string) {} }
''',
    # Children: a selector of several tags, one claimed twice, an attribute.
    "app/children.ts": '''\
import { Component, EventEmitter, Output } from '@angular/core';
@Component({ selector: 'app-one, app-uno', template: '<app-one></app-one>' })
export class One { @Output() done = new EventEmitter(); run() { this.done.emit(); } }
@Component({ selector: 'app-two', template: '' })
export class TwoA {}
@Component({ selector: 'app-two', template: '' })
export class TwoB {}
@Component({ selector: '[appThree], p:not(app-x, app-four, app-y)', template: '' })
export class Three {}
@Component({ template: '<app-uno (done)="a()"></app-uno><app-two></app-two><i appThree></i><app-four></app-four>' })
export class HostA { a() {} }
@Component({ template: '<app-one (done)="b()"></app-one><app-vat></app-vat>' })
export class HostB { b() {} }
''',
}


def _survey(root: Path, files: dict[str, str]) -> dict[str, Any]:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    out = root / "out.json"
    run_behavior_map(repo_root=root, out_path=out)
    return dict(json.loads(out.read_text()))


@pytest.fixture(scope="module")
def surveyed(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    return _survey(tmp_path_factory.mktemp("angular"), _APP)


def _edges(surveyed: dict[str, Any], *types: str) -> set[tuple[str, str, str]]:
    """The linker's edges of some types: source, type and target by name."""
    names = {node["id"]: node["name"] for node in surveyed["nodes"]}
    return {
        (names[edge["src"]], edge["type"], names[edge["dst"]])
        for edge in surveyed["edges"]
        if PASS_ID in edge["origin"] and edge["type"] in types}


def _from(surveyed: dict[str, Any], path: str) -> list[tuple[str, str, str]]:
    """What the bindings of one file reach, in the file's order."""
    nodes = {node["id"]: node for node in surveyed["nodes"]}
    return [
        (nodes[edge["src"]]["name"], edge["type"], nodes[edge["dst"]]["name"])
        for edge in sorted(surveyed["edges"], key=lambda edge: (edge["line"], edge["src"]))
        if nodes.get(edge["src"], {}).get("kind") == "directive"
        and nodes[edge["src"]]["path"] == path]


def _slice(surveyed: dict[str, Any], entry: str, *, reverse: bool) -> set[str]:
    symbols = [Symbol.from_dict(node) for node in surveyed["nodes"]]
    edges = [Edge.from_dict(edge) for edge in surveyed["edges"]]
    reached = slice_graph(symbols, edges, SliceQuery(entrypoint=entry, reverse=reverse)).node_ids
    return {symbol.name for symbol in symbols if symbol.id in reached}


def _button(surveyed: dict[str, Any], path: str) -> str:
    return next(
        str(node["id"]) for node in surveyed["nodes"]
        if node["name"] == "button:(click)" and node["path"] == path)


def _member(surveyed: dict[str, Any], name: str) -> str:
    return next(str(node["id"]) for node in surveyed["nodes"] if node["name"] == name)


def test_a_button_reaches_its_own_component_and_the_request(surveyed: dict[str, Any]) -> None:
    """Forward from a button: its component's method, the service, the HTTP
    call; and not the method of that name on the other component."""
    press = _slice(surveyed, _button(surveyed, "app/press.component.html"), reverse=False)
    assert {"PressComponent.repurposeSchleem", "SchleemService.repurpose"} <= press
    assert any(name.startswith("POST /api/schleems/") for name in press)
    assert "VatComponent.repurposeSchleem" not in press
    vat = _slice(surveyed, _button(surveyed, "app/vat.component.ts"), reverse=False)
    assert "VatComponent.repurposeSchleem" in vat
    assert not {"PressComponent.repurposeSchleem", "SchleemService.repurpose"} & vat


def test_a_method_is_reached_from_its_own_button(surveyed: dict[str, Any]) -> None:
    """Backward from a method: its component's button and no other."""
    for name, own, other in (
        ("PressComponent.repurposeSchleem", "app/press.component.html", "app/vat.component.ts"),
        ("VatComponent.repurposeSchleem", "app/vat.component.ts", "app/press.component.html"),
    ):
        symbols = [Symbol.from_dict(node) for node in surveyed["nodes"]]
        edges = [Edge.from_dict(edge) for edge in surveyed["edges"]]
        reached = slice_graph(symbols, edges, SliceQuery(
            entrypoint=_member(surveyed, name), reverse=True)).node_ids
        assert _button(surveyed, own) in reached
        assert _button(surveyed, other) not in reached
    assert "button:(click)" in _slice(
        surveyed, _member(surveyed, "SchleemService.repurpose"), reverse=True)


def test_members(surveyed: dict[str, Any]) -> None:
    """A call runs a method, or a field that holds a function; a getter read
    and a method held are references; a plain field read is left out. Nothing
    is said of another object's method, a name no class of the repository
    declares, one declared twice, or one the template binds."""
    assert _from(surveyed, "app/members.component.html") == [
        ("p:(a)", "calls", "Base.inherited"),
        ("p:(b)", "calls", "MembersComponent.overridden"),
        ("p:[c]", "references", "Base.size"),
        ("p:[c]", "references", "MembersComponent.total"),
        ("p:[d]", "references", "MembersComponent.held"),
        ("p:(f)", "calls", "MembersComponent.handler"),
        ("p:(l)", "calls", "MembersComponent.item"),
        ("p:(m)", "calls", "MembersComponent.save"),
        ("p:(m)", "calls", "MembersComponent.save"),
        ("p:(n)", "calls", "MembersComponent.save"),
        ("p:(n)", "references", "MembersComponent.held"),
    ]


def test_two_bindings_on_one_line_are_two_nodes(surveyed: dict[str, Any]) -> None:
    ids = [node["id"] for node in surveyed["nodes"] if node["name"] == "p:(m)"]
    assert len(ids) == len(set(ids)) == 2


def test_two_components_of_one_template_each_get_their_edges(surveyed: dict[str, Any]) -> None:
    assert set(_from(surveyed, "app/shared.html")) == {
        ("b:(click)", "calls", "FirstShared.go"), ("b:(click)", "calls", "SecondShared.go"),
        ("b:{{}}", "calls", "FirstShared.only")}
    assert {
        edge for edge in _edges(surveyed, "dispatches_to") if "Shared" in edge[0]
    } == {
        ("FirstShared", "dispatches_to", "b:(click)"), ("SecondShared", "dispatches_to", "b:(click)"),
        ("FirstShared", "dispatches_to", "b:{{}}")}


def test_a_template_with_no_stated_owner_is_not_linked(surveyed: dict[str, Any]) -> None:
    """A file no component names, a ``Component`` of another package, and a
    template whose value is no plain string, or may be written over."""
    for path in ("app/orphan.html", "app/other.ts", "app/unstated.ts"):
        assert _from(surveyed, path) == []


def test_places_in_an_inline_template(surveyed: dict[str, Any]) -> None:
    (node,) = [
        node for node in surveyed["nodes"]
        if node["kind"] == "directive" and node["path"] == "app/escaped.ts"]
    line = _APP["app/escaped.ts"].splitlines()[node["span"]["start_line"] - 1]
    assert line[node["span"]["start_col"]:].startswith("(click)=")
    assert _from(surveyed, "app/escaped.ts") == [("b:(click)", "calls", "Escaped.pick")]


def test_a_component_is_joined_to_its_file_and_its_children(surveyed: dict[str, Any]) -> None:
    """An element is a component when one selector alone claims its tag; a
    component that is its own child gets no edge to itself."""
    nodes = {node["id"]: node for node in surveyed["nodes"]}
    named = {
        construct: {
            (nodes[edge["src"]]["name"].rsplit("/", 1)[-1], nodes[edge["src"]]["path"],
             nodes[edge["dst"]]["name"].rsplit("/", 1)[-1], nodes[edge["dst"]]["path"])
            for edge in surveyed["edges"]
            if PASS_ID in edge["origin"] and edge["meta"].get("ref_construct") == construct}
        for construct in ("view_render", "template_element")}
    assert {(src, path) for src, _, _, path in named["view_render"]} == {
        ("PressComponent", "app/press.component.html"),
        ("MembersComponent", "app/members.component.html"),
        ("FirstShared", "app/shared.html"), ("SecondShared", "app/shared.html")}
    assert {(src, dst) for src, _, dst, _ in named["template_element"]} == {
        ("press.component.html", "VatComponent"), ("HostA", "One"), ("HostB", "One"), ("HostB", "VatComponent")}


def test_an_output_reaches_the_one_template_that_hears_it(surveyed: dict[str, Any]) -> None:
    """``saved`` is heard by one parent. ``done`` is heard by two, and which
    of them an ``emit`` runs is not known; an alias, a field that is no
    ``@Output()`` and an ``emit`` on a local are left out."""
    assert _edges(surveyed, "event_publishes") == {
        ("VatComponent.repurposeSchleem", "event_publishes", "app-vat:(saved)")}


def test_the_map_is_valid(surveyed: dict[str, Any]) -> None:
    report = surveyed["validation_report"]
    assert not report["violations"]
    (run,) = [run for run in surveyed["analysis_runs"] if run["pass"] == PASS_ID]
    assert run["edges_emitted"] and not run.get("silence_reason")


def test_a_tree_with_no_component_is_left_alone(tmp_path: Path) -> None:
    result = link_angular_templates(LinkerContext(repo_root=tmp_path))
    assert (result.symbols, result.edges) == ([], [])
    assert result.run is not None and result.run.silence_reason


def test_a_decorator_that_does_not_close_states_nothing() -> None:
    assert _decorator_values("{a: 1, b: 'x'", 0) == {}
    assert _decorator_values("{a: 1, ...r, b: 2}", 0) == {"b": (16, 17)}
