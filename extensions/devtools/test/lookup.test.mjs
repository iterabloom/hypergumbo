// SPDX-License-Identifier: AGPL-3.0-or-later
// From element facts to handler clauses (src/lib/lookup.js).
import test from "node:test";
import assert from "node:assert/strict";
import { explain, resolvePush, rootModule, handlerIds } from "../src/lib/lookup.js";
import { fixtureMap, facts } from "./fixture_map.mjs";

const push = (event, target) => JSON.stringify([["push", target ? { event, target } : { event }]]);

test("no target: the route's LiveView takes it, high", () => {
  const ex = explain(fixtureMap(), facts({ attrs: { "phx-click": "play_pause" } }));
  assert.equal(ex.items.length, 1);
  const r = ex.items[0].resolution;
  assert.deepEqual(r.handlers, ["h:SongLive:play_pause:20"]);
  assert.equal(r.confidence, "high");
  assert.match(r.how[0], /route \/songs\/:id/);
  assert.deepEqual(ex.items[0].sites.map((s) => s.trigger), ["t001"]);
  assert.equal(ex.page.rootModule, "AppWeb.SongLive");
});

test("JS command JSON with a #id target goes to the module that renders the id", () => {
  const ex = explain(fixtureMap(), facts({ attrs: { "phx-click": push("switch", "#player") } }));
  const r = ex.items[0].resolution;
  assert.deepEqual(r.handlers, ["h:PlayerLive:switch:30"]);
  assert.equal(r.module, "AppWeb.PlayerLive");
  assert.equal(r.confidence, "high");
});

test("phx-target written beside a plain event name is used", () => {
  const ex = explain(fixtureMap(), facts({ attrs: { "phx-click": "switch", "phx-target": "#player" } }));
  assert.deepEqual(ex.items[0].resolution.handlers, ["h:PlayerLive:switch:30"]);
});

test("a #id the map doesn't know falls back to the event name", () => {
  const ex = explain(fixtureMap(), facts({ attrs: { "phx-click": push("switch", "#nowhere") } }));
  const r = ex.items[0].resolution;
  assert.equal(r.confidence, "medium");
  assert.ok(r.how.some((h) => /not an id the map knows/.test(h)));
  assert.ok(r.how.some((h) => /only handle_event/.test(h)));
});

test("a #id whose module lacks the event falls back too", () => {
  const ex = explain(fixtureMap(), facts({ attrs: { "phx-click": push("delete", "#player") } }));
  const r = ex.items[0].resolution;
  assert.deepEqual(r.handlers, ["h:SongLive:delete:35"]);
  assert.ok(r.how.some((h) => /PlayerLive has no handle_event/.test(h)));
});

test("a component number: the component that targets itself, narrowed by nearby ids", () => {
  const form = { tag: "form", attrs: { id: "song-form", "phx-change": "validate", "phx-submit": "save", "phx-target": "3" } };
  const ex = explain(fixtureMap(), facts({ tag: "input", attrs: { name: "mp3" }, form, ancestors: [form] }));
  const change = ex.items.find((it) => it.binding.attribute === "phx-change");
  assert.equal(change.binding.how, "on the enclosing form");
  assert.deepEqual(change.resolution.handlers, ["h:FormComponent:validate:10", "h:FormComponent:validate:14"]);
  assert.equal(change.resolution.confidence, "high");
  assert.match(change.resolution.how[0], /renders the ids around/);
  const save = ex.items.find((it) => it.binding.attribute === "phx-submit");
  assert.equal(save.resolution.module, "AppWeb.FormComponent");
});

test("a component number with no self-targeting trigger falls back", () => {
  const ex = explain(fixtureMap(), facts({ attrs: { "phx-click": "play_pause", "phx-target": "5" } }));
  const r = ex.items[0].resolution;
  assert.ok(r.how.some((h) => /no component in the map sends "play_pause" to itself/.test(h)));
  assert.equal(r.confidence, "medium");
});

test("several components targeting themselves: low, all shown", () => {
  const map = fixtureMap();
  map.triggers.push(Object.assign({}, map.triggers[2], { id: "t050", owner: "AppWeb.OtherComponent", handlers: ["h:SongLive:validate:42"], dom_id: null }));
  map.lookup.by_trigger_event.validate.push("t050");
  const ex = explain(map, facts({ attrs: { "phx-change": "validate", "phx-target": "9" } }));
  const r = ex.items[0].resolution;
  assert.equal(r.confidence, "low");
  assert.equal(r.handlers.length, 3);
});

test("a selector target is reported, then the event name decides", () => {
  const ex = explain(fixtureMap(), facts({ attrs: { "phx-click": "refresh", "phx-target": ".thing" }, path: "/nowhere/at/all" }));
  const r = ex.items[0].resolution;
  assert.ok(r.how.some((h) => /selector the map can't follow/.test(h)));
  assert.equal(r.confidence, "low");
  assert.equal(r.handlers.length, 2);
});

test("the root's id picks a nested LiveView over the route", () => {
  const ex = explain(fixtureMap(), facts({ attrs: { "phx-click": "refresh" }, root: { id: "player", main: false } }));
  assert.deepEqual(ex.items[0].resolution.handlers, ["h:PlayerLive:refresh:50"]);
  assert.match(ex.page.rootHow, /id "player"/);
});

test("a nested root with an unknown id doesn't borrow the route", () => {
  const root = rootModule(fixtureMap(), facts({ root: { id: "phx-x", main: false } }));
  assert.equal(root.module, null);
});

test("lifecycle hook handlers: the handler when the module has none", () => {
  const ex = explain(fixtureMap(), facts({ tag: "div", attrs: { "phx-hook": "Ping", id: "ping" } }));
  assert.equal(ex.items.length, 0);
  assert.equal(ex.hooks.length, 1);
  assert.deepEqual(ex.hooks[0].handlers, ["h:Nav:ping:8"]);
  const r = resolvePush(fixtureMap(), facts(), { event: "ping", target: null }, { module: "AppWeb.SongLive", how: "x" });
  assert.deepEqual(r.handlers, ["h:Nav:ping:8"]);
  assert.equal(r.confidence, "medium");
});

test("lifecycle hook handlers: 'also sees' when the module has its own", () => {
  const map = fixtureMap();
  map.handlers["h:Nav:play_pause:3"] = Object.assign({}, map.handlers["h:Nav:ping:8"], { event: "play_pause" });
  map.lookup.by_event.play_pause.push("h:Nav:play_pause:3");
  const ex = explain(map, facts({ attrs: { "phx-click": "play_pause" } }));
  assert.deepEqual(ex.items[0].resolution.alsoSees, ["h:Nav:play_pause:3"]);
  assert.deepEqual(handlerIds(ex), ["h:SongLive:play_pause:20", "h:Nav:play_pause:3"]);
});

test("no root module: one handler is medium, none is unhandled drift", () => {
  const one = explain(fixtureMap(), facts({ attrs: { "phx-click": "delete" }, path: "/elsewhere/x/y" }));
  assert.equal(one.items[0].resolution.confidence, "medium");
  const none = explain(fixtureMap(), facts({ attrs: { "phx-click": "ghost" } }));
  assert.equal(none.items[0].kind, "unhandled");
  assert.ok(none.drift.some((d) => /"ghost"/.test(d)));
});

test("the root's route module without the event, and no fallback", () => {
  const ex = explain(fixtureMap(), facts({ attrs: { "phx-click": "switch" } }));
  const r = ex.items[0].resolution;
  assert.ok(r.how.some((h) => /SongLive has no handle_event for "switch"/.test(h)));
  assert.deepEqual(r.handlers, ["h:PlayerLive:switch:30"]);
});

test("builtin, client-only, navigation and unreadable bindings", () => {
  const ex = explain(fixtureMap(), facts({ attrs: {
    "phx-click": JSON.stringify([["push", { event: "lv:clear-flash" }], ["hide", { to: "#flash" }]]),
    "phx-click-away": JSON.stringify([["hide", { to: "#menu" }]]),
    "phx-keydown": JSON.stringify([["navigate", { href: "/x" }]]),
    "phx-blur": "[not json",
  } }));
  const kinds = ex.items.map((it) => it.kind).sort();
  assert.deepEqual(kinds, ["builtin", "client_only", "navigation", "unreadable"]);
  assert.equal(ex.items.find((it) => it.kind === "builtin").resolution.confidence, "high");
});

test("a click on a child goes to the enclosing phx-click", () => {
  const ex = explain(fixtureMap(), facts({ tag: "svg", attrs: {}, ancestors: [{ tag: "button", attrs: { "phx-click": "play_pause" } }] }));
  assert.equal(ex.items[0].binding.how, "on an enclosing <button>");
});

test("route choices, unknown hooks and unmatched paths are reported", () => {
  const map = fixtureMap();
  const ex = explain(map, facts({ tag: "div", attrs: { "phx-hook": "Gone" }, path: "/a/b", root: { id: "x", main: true } }));
  assert.deepEqual(ex.page.routeChoices.sort(), ["AppWeb.ALive", "AppWeb.BLive"]);
  assert.ok(ex.drift.some((d) => /hook "Gone"/.test(d)));
  const lost = explain(map, facts({ attrs: {}, path: "/x/y/z/w" }));
  assert.ok(lost.drift.some((d) => /matches no live route/.test(d)));
  assert.equal(explain(Object.assign(map, { routes: [] }), facts({ path: "/q" })).drift.length, 0);
});

test("missing pieces of a map or of the facts don't throw", () => {
  const ex = explain({ handlers: {}, triggers: [] }, { url: null, chain: null, root: null, form: null });
  assert.deepEqual(ex.items, []);
  assert.equal(ex.page.host, null);
  const r = rootModule({}, {});
  assert.equal(r.module, null);
});
