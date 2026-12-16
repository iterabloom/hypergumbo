// SPDX-License-Identifier: AGPL-3.0-or-later
// The scripts that run in the browser, run here in node:vm with fakes: the
// element-facts expression, the frame observer, and the bundled background
// and relay. Also the build's manifests and icons.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import vm from "node:vm";
import zlib from "node:zlib";
import { fileURLToPath } from "node:url";
import { FACTS_EXPRESSION } from "../src/lib/element_facts.js";
import { bundle, manifestFor, iconPng, build, GECKO_ID } from "../scripts/build.mjs";
import { fixtureMap } from "./fixture_map.mjs";

// Objects made inside node:vm have another realm's prototypes, so compare
// them as plain JSON.
const eq = (actual, expected) => assert.deepEqual(JSON.parse(JSON.stringify(actual)), expected);

const SRC = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "src");

// --- a tiny DOM, enough for FACTS_EXPRESSION ---------------------------------
function node(tag, attrs = {}, parent = null) {
  const n = {
    nodeType: 1, tagName: tag.toUpperCase(), parentElement: parent, previousSibling: null,
    attributes: Object.entries(attrs).map(([name, value]) => ({ name, value })),
    get id() { return attrs.id || ""; },
    getAttribute: (k) => (k in attrs ? attrs[k] : null),
    hasAttribute: (k) => k in attrs,
    closest(sel) {
      const wants = sel.split(",").map((s) => s.trim());
      for (let x = this; x; x = x.parentElement) {
        for (const w of wants) {
          const m = /^\[([\w-]+)\]$/.exec(w);
          if (m && x.hasAttribute(m[1])) return x;
          if (w === x.tagName.toLowerCase()) return x;
        }
      }
      return null;
    },
  };
  return n;
}

function runFacts(el, extra = {}) {
  const ctx = Object.assign({ $0: el, location: { protocol: "http:", host: "localhost:4000", pathname: "/songs/7" }, window: {} }, extra);
  return vm.runInNewContext(FACTS_EXPRESSION, ctx);
}

test("the facts expression reads phx attributes, the root, the form and the component", () => {
  const root = node("div", { id: "phx-F1", "data-phx-session": "s", "data-phx-main": "" });
  const comp = node("div", { "data-phx-component": "3", id: "song-form-wrap" }, root);
  const form = node("form", { "phx-change": "validate", "phx-target": "3", class: "x" }, comp);
  const hooked = node("div", { "phx-hook": "Sortable", "data-group": "songs", "data-very-long-attribute-name-that-is-ignored-x": "y" }, form);
  const input = node("input", { name: "mp3", "phx-debounce": "300", value: "do-not-read" }, hooked);
  const f = runFacts(input, { window: { liveSocket: { version: () => "1.0.2" } } });
  assert.equal(f.url.path, "/songs/7");
  eq(f.chain[0].attrs, { "phx-debounce": "300" });
  eq(f.chain.map((c) => c.tag), ["input", "div", "form", "div", "div"]);
  assert.equal(f.chain[1].attrs["data-group"], "songs");
  assert.equal("data-very-long-attribute-name-that-is-ignored-x" in f.chain[1].attrs, false);
  eq(f.root, { id: "phx-F1", main: true });
  assert.equal(f.component, "3");
  assert.equal(f.form.attrs["phx-change"], "validate");
  assert.equal(f.liveview_version, "1.0.2");
  assert.equal(JSON.stringify(f).includes("do-not-read"), false);
});

test("the facts expression: no element, dev annotations, long values, a throwing version", () => {
  eq(runFacts(undefined), { error: "no_element" });
  eq(runFacts({ nodeType: 3 }), { error: "no_element" });
  const parent = node("section", {});
  const el = node("button", { "phx-click": "x".repeat(5000) }, parent);
  parent.previousSibling = { nodeType: 8, nodeValue: " <AppWeb.SongLive.render> lib/app_web/live/song_live.ex:12 ", previousSibling: null };
  const f = runFacts(el, { window: { get liveSocket() { throw new Error("no"); } } });
  assert.equal(f.chain[0].attrs["phx-click"].length, 2000);
  assert.equal(f.dev_location, "<AppWeb.SongLive.render> lib/app_web/live/song_live.ex:12");
  assert.equal(f.liveview_version, null);
  assert.equal(f.root, null);
  const loc = runFacts(node("a", { "data-phx-loc": "42" }));
  assert.equal(loc.dev_location, "42");
});

// --- the frame observer --------------------------------------------------------
function observerWorld() {
  const posted = [];
  const sent = [];
  class FakeSocket {
    constructor(url) { this.url = url; this.listeners = []; }
    addEventListener(type, fn) { if (type === "message") this.listeners.push(fn); }
    send(data) { sent.push(data); return "sent"; }
    receive(data) { for (const fn of this.listeners) fn({ data }); }
  }
  const window = {
    WebSocket: FakeSocket,
    location: { origin: "http://localhost:4000", href: "http://localhost:4000/songs/7" },
    postMessage(msg, origin) { posted.push({ msg: JSON.parse(JSON.stringify(msg)), origin }); },
  };
  const ctx = vm.createContext({ window, URL, URLSearchParams, Date, JSON, Proxy, Reflect, WeakMap, Number, Object, Array, String });
  vm.runInContext(fs.readFileSync(path.join(SRC, "observer_main.js"), "utf8"), ctx);
  return { window, posted, sent, FakeSocket, ctx };
}

test("the observer passes frames on unchanged and posts only keys and names", () => {
  const w = observerWorld();
  const ws = new w.window.WebSocket("ws://localhost:4000/live/websocket?vsn=2.0.0&_csrf_token=t");
  assert.ok(ws instanceof w.FakeSocket);
  const form = JSON.stringify(["4", "7", "lv:phx-1", "event", { type: "form", event: "validate", value: "songs%5B0%5D%5Btitle%5D=Secret+Song&_target=songs%5B0%5D%5Btitle%5D", cid: 3 }]);
  assert.equal(ws.send(form), "sent");
  eq(w.sent, [form]);
  ws.send(JSON.stringify(["4", "8", "lv:phx-1", "event", { type: "click", event: "delete", value: { id: "s3cr3t-id" } }]));
  ws.send(JSON.stringify(["4", "4", "lv:phx-1", "phx_join", { url: "http://localhost:4000/songs/7?token=q" }]));
  ws.send(JSON.stringify(["4", "9", "lv:phx-1", "heartbeat", {}]));
  ws.send("not json");
  ws.send(new ArrayBuffer(4));
  ws.receive(JSON.stringify(["4", "7", "lv:phx-1", "phx_reply", { status: "ok", response: { diff: { e: [["pause", { at: 3 }]] } } }]));
  ws.receive(JSON.stringify({ topic: "lv:phx-1", event: "diff", payload: { e: [["play", {}], "junk"] }, ref: null }));
  ws.receive(JSON.stringify(["4", null, "lv:phx-1", "diff", { "0": "x" }]));
  ws.receive(JSON.stringify(["4", null, "lv:phx-1", "live_patch", { to: "/x" }]));
  const msgs = w.posted.map((p) => p.msg);
  assert.ok(w.posted.every((p) => p.origin === "http://localhost:4000"));
  eq(msgs.map((m) => m.kind), ["socket", "out", "out", "join", "reply", "push", "nav"]);
  const out = msgs[1];
  eq([out.event, out.type, out.keys, out.target, out.cid], ["validate", "form", ["songs", "_target"], ["songs", "0", "title"], 3]);
  eq(msgs[2].keys, ["id"]);
  assert.equal(msgs[3].path, "/songs/7");
  eq(msgs[4].events, ["pause"]);
  eq(msgs[5].events, ["play"]);
  const text = JSON.stringify(msgs);
  for (const secret of ["Secret", "s3cr3t", "token=q", "at\":3"]) assert.equal(text.includes(secret), false, secret);
});

test("the observer ignores other sockets, reports unknown versions, and installs once", () => {
  const w = observerWorld();
  const plain = new w.window.WebSocket("wss://chat.example/socket");
  plain.send(JSON.stringify(["1", "1", "t", "event", { event: "x" }]));
  const future = new w.window.WebSocket("ws://h/live/websocket?vsn=3.0.0");
  future.send(JSON.stringify(["1", "1", "t", "event", { event: "x" }]));
  const bad = new w.window.WebSocket("::::");
  bad.send("x");
  eq(w.posted.map((p) => [p.msg.kind, p.msg.readable]), [["socket", false]]);
  const before = w.window.WebSocket;
  vm.runInContext(fs.readFileSync(path.join(SRC, "observer_main.js"), "utf8"), w.ctx);
  assert.equal(w.window.WebSocket, before);
});

test("the observer survives a page that throws, and limits its rate", () => {
  const w = observerWorld();
  w.window.postMessage = () => { throw new Error("blocked"); };
  const ws = new w.window.WebSocket("ws://h/live/websocket?vsn=1.0.0");
  ws.send(JSON.stringify({ topic: "t", event: "event", ref: 1, payload: { event: "x", value: "a=1" } }));
  assert.equal(w.sent.length, 1);
  const v = observerWorld();
  const s = new v.window.WebSocket("ws://h/live/websocket?vsn=2.0.0");
  for (let i = 0; i < 400; i++) s.send(JSON.stringify(["1", String(i), "t", "event", { event: "e", value: "%zz=1" }]));
  assert.ok(v.posted.length <= 201);
  assert.equal(v.sent.length, 400);
});

// --- the build -----------------------------------------------------------------
test("manifests differ only where the browsers do", () => {
  const base = JSON.parse(fs.readFileSync(path.join(SRC, "manifest.base.json"), "utf8"));
  const ff = manifestFor("firefox", base);
  const cr = manifestFor("chrome", base);
  assert.equal(ff.browser_specific_settings.gecko.id, GECKO_ID);
  assert.ok(ff.optional_permissions.includes("devtools"));
  assert.equal(cr.browser_specific_settings, undefined);
  assert.equal(cr.optional_permissions.includes("devtools"), false);
  assert.equal(cr.minimum_chrome_version, "121");
  eq(Object.keys(cr.background).sort(), ["scripts", "service_worker"]);
  assert.throws(() => manifestFor("safari", base), /unknown browser/);
});

test("icons are valid PNGs", () => {
  const png = iconPng(16);
  eq([...png.subarray(0, 8)], [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
  const idat = png.indexOf("IDAT");
  const len = png.readUInt32BE(idat - 4);
  assert.equal(zlib.inflateSync(png.subarray(idat + 4, idat + 4 + len)).length, 16 * (16 * 4 + 1));
});

test("the bundler refuses what it can't bundle", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "hg-bundle-"));
  fs.writeFileSync(path.join(dir, "a.mjs"), 'import { x } from "./b.mjs";\nconsole.log(x);\n');
  fs.writeFileSync(path.join(dir, "b.mjs"), 'import { y } from "./a.mjs";\nexport const x = 1;\n');
  assert.throws(() => bundle(path.join(dir, "a.mjs")), /import cycle/);
  fs.writeFileSync(path.join(dir, "c.mjs"), 'import { 1x } from "./d.mjs";\n');
  fs.writeFileSync(path.join(dir, "d.mjs"), "export const z = 1;\n");
  assert.throws(() => bundle(path.join(dir, "c.mjs")), /can't bundle import/);
  fs.writeFileSync(path.join(dir, "e.mjs"), 'import { z as w } from "./d.mjs";\nexport default w;\n');
  assert.throws(() => bundle(path.join(dir, "e.mjs")), /can't bundle a statement/);
  fs.writeFileSync(path.join(dir, "f.mjs"), 'import { z as w } from "./d.mjs";\nimport { z } from "./d.mjs";\nglobalThis.out = [w, z];\n');
  const ctx = vm.createContext({});
  vm.runInContext(bundle(path.join(dir, "f.mjs")), ctx);
  eq(ctx.out, [1, 1]);
});

test("a build writes both browsers' folders", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "hg-build-"));
  for (const b of ["chrome", "firefox"]) {
    const out = build(b, dir);
    const m = JSON.parse(fs.readFileSync(path.join(out, "manifest.json"), "utf8"));
    assert.equal(m.version, JSON.parse(fs.readFileSync(path.join(SRC, "..", "package.json"), "utf8")).version);
    assert.equal(fs.existsSync(path.join(out, "manifest.base.json")), false);
    assert.ok(fs.existsSync(path.join(out, "icons", "icon-128.png")));
    assert.ok(!/^import /m.test(fs.readFileSync(path.join(out, "background.js"), "utf8")));
  }
});

// --- the bundled background and relay, with a fake browser ----------------------
function fakeBrowser({ granted = true } = {}) {
  const local = {};
  const session = {};
  const area = (data) => ({
    async get(keys) {
      const out = {};
      for (const k of Array.isArray(keys) ? keys : [keys]) if (k in data) out[k] = JSON.parse(JSON.stringify(data[k]));
      return out;
    },
    async set(obj) { Object.assign(data, JSON.parse(JSON.stringify(obj))); },
    async remove(k) { delete data[k]; },
  });
  const listeners = {};
  const ev = (name) => ({ addListener(fn) { listeners[name] = fn; } });
  let registered = [];
  const broadcasts = [];
  const api = {
    runtime: {
      getBrowserInfo: () => ({ name: "Firefox" }),
      onMessage: ev("message"), onInstalled: ev("installed"), onStartup: ev("startup"),
      async sendMessage(m) { broadcasts.push(m); },
    },
    storage: { local: area(local), session: area(session) },
    permissions: { async contains() { return granted; }, onRemoved: ev("permRemoved") },
    scripting: {
      async getRegisteredContentScripts({ ids }) { return registered.filter((s) => ids.includes(s.id)); },
      async unregisterContentScripts({ ids }) { registered = registered.filter((s) => !ids.includes(s.id)); },
      async registerContentScripts(list) { registered.push(...list); },
    },
    tabs: { onRemoved: ev("tabRemoved") },
  };
  return { api, local, session, listeners, broadcasts, get registered() { return registered; } };
}

function call(fake, msg, sender = {}) {
  return new Promise((resolve) => {
    const keep = fake.listeners.message(msg, sender, resolve);
    if (keep !== true) resolve(keep);
  });
}

const tick = () => new Promise((r) => setTimeout(r, 5));

test("the background registers the observer only where the grant holds", async () => {
  const fake = fakeBrowser();
  const code = bundle(path.join(SRC, "background.js"));
  vm.runInNewContext(code, { browser: fake.api, globalThis: { browser: fake.api } });
  fake.local.sites = { "localhost:4000": { observe: true }, "example.com": { observe: false }, "localhost:5000": { observe: true }, x: null };
  eq(await call(fake, { type: "observer-sync" }), { ok: true });
  eq(fake.registered.map((s) => [s.id, s.world || "ISOLATED", s.matches]),
    [["hg-observer-main", "MAIN", ["*://localhost/*"]], ["hg-observer-relay", "ISOLATED", ["*://localhost/*"]]]);
  fake.local.sites = {};
  fake.listeners.permRemoved();
  fake.listeners.installed();
  fake.listeners.startup();
  await tick();
  eq(fake.registered, []);
  const denied = fakeBrowser({ granted: false });
  vm.runInNewContext(code, { globalThis: { browser: denied.api } });
  denied.local.sites = { h: { observe: true } };
  await call(denied, { type: "observer-sync" });
  eq(denied.registered, []);
});

test("the background keeps frames per tab and answers the pane and the panel", async () => {
  const fake = fakeBrowser();
  vm.runInNewContext(bundle(path.join(SRC, "background.js")), { globalThis: { browser: fake.api } });
  const tab = { tab: { id: 7 } };
  fake.listeners.message({ type: "frame", obs: { kind: "out", t: 1, topic: "lv:1", ref: "5", event: "play_pause", keys: [], value: "x" } }, tab);
  fake.listeners.message({ type: "frame", obs: { kind: "push", t: 2, topic: "lv:1", events: ["pause"] } }, tab);
  fake.listeners.message({ type: "frame", obs: { kind: "bogus" } }, tab);
  fake.listeners.message({ type: "frame", obs: { kind: "push", t: 2, events: [] } }, {});
  await tick();
  assert.equal(fake.session["obs:7"].length, 2);
  assert.equal("value" in fake.session["obs:7"][0], false);
  assert.ok(fake.broadcasts.some((m) => m.type === "observed" && m.tabId === 7));
  const latest = await call(fake, { type: "observed-for", tabId: 7, event: "play_pause" });
  eq(latest.interaction.pushedEvents, ["pause"]);
  assert.equal((await call(fake, { type: "observed-for", tabId: 7, event: "none" })).interaction, null);
  const tl = await call(fake, { type: "timeline", tabId: 7 });
  assert.equal(tl.observations.length, 2);
  assert.equal(tl.interactions.length, 1);
  eq(await call(fake, { type: "clear-timeline", tabId: 7 }), { ok: true });
  assert.equal("obs:7" in fake.session, false);
  fake.session["obs:8"] = [];
  fake.listeners.tabRemoved(8);
  await tick();
  assert.equal("obs:8" in fake.session, false);
  assert.equal(await call(fake, null), false);
  assert.equal(await call(fake, { type: "something-else" }), false);
});

test("the background reports storage failures instead of hanging", async () => {
  const fake = fakeBrowser();
  vm.runInNewContext(bundle(path.join(SRC, "background.js")), { globalThis: { browser: fake.api } });
  fake.api.storage.session.get = async () => { throw new Error("gone"); };
  fake.api.storage.session.remove = async () => { throw new Error("gone"); };
  eq(await call(fake, { type: "timeline", tabId: 1 }), { ok: false });
  eq(await call(fake, { type: "clear-timeline", tabId: 1 }), { ok: false });
  fake.api.scripting.getRegisteredContentScripts = async () => { throw new Error("old browser"); };
  fake.api.permissions.contains = async () => { throw new Error("bad pattern"); };
  fake.local.sites = { h: { observe: true } };
  eq(await call(fake, { type: "observer-sync" }), { ok: true });
  fake.api.scripting.registerContentScripts = async () => { throw new Error("no"); };
  fake.api.permissions.contains = async () => true;
  eq(await call(fake, { type: "observer-sync" }), { ok: false });
  fake.api.runtime.sendMessage = async () => { throw new Error("nobody listening"); };
  fake.api.storage.session.get = async () => ({});
  fake.listeners.message({ type: "frame", obs: { kind: "push", t: 2, topic: "t", events: ["a"] } }, { tab: { id: 3 } });
  await tick();
});

test("the relay forwards only clean messages from its own window", () => {
  const sent = [];
  let handler = null;
  const window = { addEventListener(type, fn) { handler = fn; } };
  const chrome = { runtime: { sendMessage(m) { sent.push(m); return Promise.resolve(); } } };
  vm.runInNewContext(bundle(path.join(SRC, "observer_relay.js")), { window, globalThis: { chrome } });
  handler({ source: window, data: { source: "hg-observer-v1", kind: "push", t: 1, topic: "t", events: ["a"], value: "v" } });
  handler({ source: {}, data: { source: "hg-observer-v1", kind: "push", t: 1, events: ["b"] } });
  handler({ source: window, data: { source: "page", kind: "push" } });
  assert.equal(sent.length, 1);
  assert.equal("value" in sent[0].obs, false);
  chrome.runtime.sendMessage = () => { throw new Error("extension reloaded"); };
  handler({ source: window, data: { source: "hg-observer-v1", kind: "push", t: 1, events: ["c"] } });
  chrome.runtime.sendMessage = () => undefined;
  handler({ source: window, data: { source: "hg-observer-v1", kind: "push", t: 1, events: ["d"] } });
});

test("check-map: every resolved trigger of the fixture lands on its clauses", async () => {
  const { checkMap, factsFor } = await import("../scripts/check-map.mjs");
  const map = fixtureMap();
  const rows = checkMap(map);
  assert.ok(rows.length >= 4);
  for (const r of rows) assert.ok(r.ok, `${r.trigger} ${r.event}: want ${r.want} got ${r.got}`);
  // A LiveView no route leads to is found by its live_render id.
  const unrouted = { ...map, routes: [] };
  const t = map.triggers.find((x) => x.kind === "server_event" && !x.target);
  assert.equal(factsFor(unrouted, t).root.main, false);
});

test("the bundled background talks to the bridge only with the permission, and stores the map it rebuilds", async () => {
  const fake = fakeBrowser({ granted: false });
  vm.runInNewContext(bundle(path.join(SRC, "background.js")), { setTimeout, clearTimeout, globalThis: { browser: fake.api } });
  const off = await call(fake, { type: "bridge", op: "hello" });
  assert.equal(off.ok, false);
  assert.match(off.error, /bridge is off/);
  const map = fixtureMap();
  const ports = [];
  fake.api.permissions.contains = async (p) => Boolean(p && p.permissions && p.permissions[0] === "nativeMessaging");
  fake.api.runtime.connectNative = (name) => {
    const on = { message: [], disconnect: [] };
    const port = {
      onMessage: { addListener: (f) => on.message.push(f) },
      onDisconnect: { addListener: (f) => on.disconnect.push(f) },
      disconnect() {},
      postMessage(m) {
        ports.push([name, m.type]);
        const replies = m.type === "refresh"
          ? [{ id: m.id, ok: true, type: "map-chunk", index: 0, count: 1, data: JSON.stringify(map) }, { id: m.id, ok: true, done: true }]
          : [{ id: m.id, ok: true, version: "11.1.0", repos: [{ key: "k1", name: map.repo }], editor: null, tracker: false }];
        setTimeout(() => replies.forEach((r) => on.message.forEach((f) => f(r))), 0);
      },
    };
    return port;
  };
  assert.equal((await call(fake, { type: "bridge", op: "hello" })).version, "11.1.0");
  eq(fake.local.bridgeHello.repos, [{ key: "k1", name: map.repo }]);
  const fresh = await call(fake, { type: "bridge", op: "refresh", repo: "k1" });
  assert.ok(fresh.ok);
  assert.ok(fake.local.maps[fresh.key]);
  assert.equal(fake.local.mapBridge[fresh.key], "k1");
  eq(ports, [["io.hypergumbo.bridge", "hello"], ["io.hypergumbo.bridge", "refresh"]]);
  fake.api.runtime.connectNative = () => { throw new Error("Specified native messaging host not found."); };
  assert.match((await call(fake, { type: "bridge", op: "hello" })).error, /not installed for this browser/);
});
