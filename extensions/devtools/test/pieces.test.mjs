// SPDX-License-Identifier: AGPL-3.0-or-later
// Routes, bindings, plain text, the badge and the map store.
import test from "node:test";
import assert from "node:assert/strict";
import { fit, matchRoute } from "../src/lib/routes.js";
import { parseBinding, effectiveBindings, hooksInChain } from "../src/lib/element_facts.js";
import { summarize, effectLine, effectTree, directEffects, receivers, listJoin, confidenceText, EFFECT_TEXT } from "../src/lib/plain.js";
import { badge, normalHost } from "../src/lib/badge.js";
import { validateMap, mapKey, indexEntry, siteSettings, makeStore, productionHosts, SCHEMA } from "../src/lib/store.js";
import { fixtureMap, facts } from "./fixture_map.mjs";

test("route fit: literals, params, globs and mismatches", () => {
  assert.deepEqual(fit("/songs/:id", "/songs/7"), { literal: 1, params: 1, glob: false });
  assert.equal(fit("/songs/:id", "/songs"), null);
  assert.equal(fit("/songs", "/songs/7"), null);
  assert.equal(fit("/songs/:id", "/albums/7"), null);
  assert.deepEqual(fit("/files/*path", "/files/a/b"), { literal: 1, params: 0, glob: true });
  assert.deepEqual(fit("/", "/"), { literal: 0, params: 0, glob: false });
  assert.deepEqual(fit("/n/:x", "/n/%E2%9C%93"), { literal: 1, params: 1, glob: false });
  assert.deepEqual(fit("/n/%zz", "/n/%zz"), { literal: 2, params: 0, glob: false });
});

test("route match prefers literals and reports ties", () => {
  const routes = fixtureMap().routes;
  assert.deepEqual(matchRoute("/songs/new", routes).liveViews, ["AppWeb.FormLive"]);
  assert.deepEqual(matchRoute("/songs/9", routes).liveViews, ["AppWeb.SongLive"]);
  assert.deepEqual(matchRoute("/files/x/y", routes).liveViews, ["AppWeb.FilesLive"]);
  assert.equal(matchRoute("/a/b", routes).best.length, 2);
  assert.deepEqual(matchRoute("/zzz", routes), { best: [], liveViews: [] });
  assert.deepEqual(matchRoute("/x", null), { best: [], liveViews: [] });
  assert.deepEqual(matchRoute("/x", [null, { pattern: 3 }]), { best: [], liveViews: [] });
});

test("parseBinding reads plain names and JS commands", () => {
  assert.deepEqual(parseBinding("save"), { pushes: [{ event: "save", target: null }], navigations: [], clientOnly: [], unreadable: false });
  assert.deepEqual(parseBinding("  ").pushes, []);
  assert.deepEqual(parseBinding(null).pushes, []);
  const js = parseBinding(JSON.stringify([["push", { event: "a", target: 3 }], ["patch", {}], ["toggle", {}], ["push", {}], "x", [1]]));
  assert.deepEqual(js.pushes, [{ event: "a", target: "3" }]);
  assert.deepEqual(js.navigations, ["patch"]);
  assert.deepEqual(js.clientOnly, ["toggle"]);
  assert.equal(parseBinding("[1,").unreadable, true);
  assert.equal(parseBinding("[ ]").unreadable, false);
  assert.equal(parseBinding(JSON.stringify([["push", null]])).pushes.length, 0);
  assert.equal(parseBinding("[{\"a\":1}]").unreadable, false);
});

test("effective bindings: own, enclosing click, form; hooks in the chain", () => {
  const form = { tag: "form", attrs: { "phx-change": "v", "phx-submit": "s" } };
  const f = facts({ attrs: { "phx-keyup": "k", "phx-click": "c", "phx-hook": "H", id: "me" }, form, ancestors: [{ tag: "div", attrs: { "phx-click": "outer" } }] });
  const b = effectiveBindings(f);
  assert.deepEqual(b.map((x) => x.attribute), ["phx-keyup", "phx-click", "phx-change", "phx-submit"]);
  const g = facts({ attrs: {}, ancestors: [{ tag: "li", attrs: { "phx-click": "outer", "phx-hook": "Row", id: "r" } }] });
  assert.deepEqual(effectiveBindings(g).map((x) => x.value), ["outer"]);
  assert.deepEqual(hooksInChain(g), [{ name: "Row", depth: 1, id: "r" }]);
  assert.deepEqual(effectiveBindings(null), []);
  assert.deepEqual(hooksInChain({}), []);
  const twice = { chain: [{ depth: 0, tag: "a", attrs: { "phx-click": "x" } }, { depth: 0, tag: "a", attrs: { "phx-click": "x" } }] };
  assert.equal(effectiveBindings(twice).length, 1);
});

test("plain text: effect lines from templates", () => {
  assert.equal(effectLine({ kind: "db_read", call: "Repo.get" }).plain, EFFECT_TEXT.db_read);
  assert.equal(effectLine({ kind: "push_to_browser", call: "push_event", event: "pong" }).plain, 'tells your browser to run "pong"');
  assert.match(effectLine({ kind: "broadcast", call: "b", message_tags: ["Play"] }).plain, /\(Play\)/);
  const odd = effectLine({ kind: "teleport" });
  assert.equal(odd.plain, "teleport");
  assert.equal(odd.irreversible, false);
  assert.equal(effectLine({ kind: "x", call: "M.f", at: "a:1" }).plain, "M.f");
  assert.equal(listJoin([]), "");
  assert.equal(listJoin(["a", "b", "c"]), "a, b and c");
  assert.equal(confidenceText("high"), "The code says this directly.");
  assert.equal(confidenceText("weird"), "Unknown confidence.");
});

test("plain text: a handler summary groups effects under their function", () => {
  const map = fixtureMap();
  const s = summarize("h:SongLive:play_pause:20", map.handlers["h:SongLive:play_pause:20"]);
  assert.match(s.sentences[0], /handle_event\("play_pause"\) in SongLive, at song_live\.ex:20-32/);
  assert.match(s.sentences.join(" "), /3 different paths/);
  assert.match(s.sentences.join(" "), /PlayerLive and SongLive receive it/);
  assert.equal(s.irreversible, true);
  assert.deepEqual(s.own, []);
  const pause = s.tree[0];
  assert.deepEqual(pause.effects.map((e) => e.kind), ["db_write"]);
  assert.deepEqual(pause.children[0].effects.map((e) => e.kind), ["broadcast"]);
  assert.equal(pause.children[0].children[0].folded, true);
  assert.equal(receivers(map.handlers["h:SongLive:play_pause:20"]).length, 3);
  const del = summarize("x", map.handlers["h:SongLive:delete:35"]);
  assert.equal(del.own.length, 4);
  assert.deepEqual(del.replies[0].jsReceivers, ["assets/js/app.js:12"]);
  const bare = summarize("y", { module: "M", event: "e", file: "f.ex", line: 3, branches: [{ head: "x", lines: [1, 2] }] });
  assert.match(bare.sentences.join(" "), /no database, file/);
  assert.match(bare.sentences.join(" "), /only when a condition holds/);
  assert.equal(bare.where, "f.ex:3");
  assert.deepEqual(directEffects({}), []);
  assert.deepEqual(effectTree({}), []);
  assert.deepEqual(receivers({}), []);
});

test("badge: host always, production when marked, emphasis only with irreversible effects", () => {
  assert.equal(badge("Example.com.", [], true).text, "example.com");
  assert.equal(badge("", null, false).text, "no host");
  const p = badge("example.com", ["EXAMPLE.com"], false);
  assert.equal(p.text, "production: example.com");
  assert.equal(p.emphasis, false);
  const e = badge("example.com", ["example.com"], true);
  assert.equal(e.emphasis, true);
  assert.match(e.note, /marked as production/);
  assert.equal(normalHost(null), "");
});

test("store: schema checks, keys and settings", () => {
  assert.deepEqual(validateMap(fixtureMap()), []);
  assert.deepEqual(validateMap([]), ["The file is not a JSON object."]);
  const bad = validateMap({ schema: "nope", triggers: {}, handlers: [], lookup: null, hooks: {} });
  assert.equal(bad.length, 5);
  assert.match(bad[0], new RegExp(SCHEMA.replace(/[.]/g, "\\.")));
  assert.equal(mapKey(fixtureMap()), "app@0123456789ab");
  assert.equal(mapKey({ dirty: true }), "repo@nocommit+dirty");
  assert.deepEqual(indexEntry({}, "k", "t"), { key: "k", repo: "", commit: null, dirty: false, loadedAt: "t", triggers: 0, handlers: 0 });
  assert.deepEqual(siteSettings({ h: { map: "k", production: 1 } }, "h"), { map: "k", production: true, observe: false });
  assert.deepEqual(siteSettings(null, "h"), { map: null, production: false, observe: false });
  assert.deepEqual(productionHosts({ a: { production: true }, b: {}, c: null }), ["a"]);
  assert.deepEqual(productionHosts(undefined), []);
});

function fakeStorage() {
  const data = {};
  return {
    data,
    async get(keys) {
      const ks = Array.isArray(keys) ? keys : [keys];
      const out = {};
      for (const k of ks) if (k in data) out[k] = JSON.parse(JSON.stringify(data[k]));
      return out;
    },
    async set(obj) { for (const [k, v] of Object.entries(obj)) data[k] = JSON.parse(JSON.stringify(v)); },
  };
}

test("store: add, choose, set sites, remove", async () => {
  const local = fakeStorage();
  const store = makeStore({ storage: { local } });
  assert.equal((await store.mapFor("h")).map, null);
  const key = await store.addMap(fixtureMap());
  const other = await store.addMap(Object.assign(fixtureMap(), { commit: "ffffffffffffffff" }));
  assert.equal((await store.all()).defaultMap, key);
  await store.addMap(fixtureMap());
  assert.equal((await store.all()).mapIndex.length, 2);
  await store.setSite("prod.example", { map: other, production: true });
  assert.equal((await store.mapFor("prod.example")).key, other);
  assert.equal((await store.mapFor("dev.example")).key, key);
  await store.setDefault(other);
  await store.removeMap(other);
  const all = await store.all();
  assert.equal(all.defaultMap, key);
  assert.equal(all.sites["prod.example"].map, null);
  await store.removeMap(key);
  assert.equal((await store.all()).defaultMap, null);
  await store.setDefault("gone");
  assert.equal((await store.mapFor("x")).map, null);
  await store.addMap(fixtureMap());
  await store.setDefault("gone");
  await store.removeMap("app@0123456789ab");
  assert.equal((await store.all()).defaultMap, "gone");
});
