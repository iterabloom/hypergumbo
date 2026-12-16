// SPDX-License-Identifier: AGPL-3.0-or-later
// Talking to the local bridge, with a fake native port in place of the browser's.
import test from "node:test";
import assert from "node:assert/strict";
import {
  HOST_NAME, call, notInstalled, joinChunks, repoFor, clauseRef, openTarget, reportTitle, driftText, makeBridgeHandler,
} from "../src/lib/bridge.js";
import { validateMap, mapKey } from "../src/lib/store.js";
import { fixtureMap } from "./fixture_map.mjs";

/** A port that answers each posted request with the replies `answer` gives. */
function fakeConnect(answer, log = []) {
  return (name) => {
    const listeners = { message: [], disconnect: [] };
    const port = {
      name,
      onMessage: { addListener: (f) => listeners.message.push(f) },
      onDisconnect: { addListener: (f) => listeners.disconnect.push(f) },
      disconnected: false,
      disconnect() { this.disconnected = true; },
      postMessage(msg) {
        log.push({ name, msg, port });
        queueMicrotask(() => {
          const replies = answer(msg);
          if (replies === "close") {
            for (const f of listeners.disconnect) f({ error: { message: "Specified native messaging host not found." } });
            return;
          }
          for (const r of replies) for (const f of listeners.message) f(r);
        });
      },
    };
    return port;
  };
}

test("one request, one port: the reply with the request's id ends it, others are ignored", async () => {
  const log = [];
  const connect = fakeConnect((m) => [{ id: m.id + 1000, ok: true, stray: true }, { id: m.id, ok: true, version: "11.1.0" }], log);
  const { final, chunks } = await call(connect, { type: "hello" });
  assert.equal(final.version, "11.1.0");
  assert.deepEqual(chunks, []);
  assert.equal(log[0].name, HOST_NAME);
  assert.equal(log[0].msg.type, "hello");
  assert.ok(log[0].port.disconnected);
});

test("refresh collects the map chunks before the done reply, and they join in order", async () => {
  const text = JSON.stringify(fixtureMap());
  const half = Math.floor(text.length / 2);
  const connect = fakeConnect((m) => [
    { id: m.id, ok: true, type: "map-chunk", index: 1, count: 2, data: text.slice(half) },
    { id: m.id, ok: true, type: "map-chunk", index: 0, count: 2, data: text.slice(0, half) },
    { id: m.id, ok: true, done: true, repo: "abc", bytes: text.length },
  ]);
  const { final, chunks } = await call(connect, { type: "refresh", repo: "abc" });
  assert.ok(final.done);
  assert.equal(joinChunks(chunks), text);
});

test("joining refuses missing, malformed and absent chunks", () => {
  assert.throws(() => joinChunks([]), /no map/);
  assert.throws(() => joinChunks([{ index: 0, count: 2, data: "a" }]), /incomplete/);
  assert.throws(() => joinChunks([{ index: 2, count: 2, data: "a" }]), /malformed/);
  assert.throws(() => joinChunks([{ index: 0, count: 1, data: 5 }]), /malformed/);
});

test("a host that isn't installed, refuses us, or times out gives a sentence that says what to do", async () => {
  await assert.rejects(call(fakeConnect(() => "close"), { type: "hello" }), /not installed for this browser/);
  await assert.rejects(call(() => { throw new Error("Access to the specified native messaging host is forbidden."); }, { type: "hello" }),
    /refused this extension/);
  await assert.rejects(call(fakeConnect(() => []), { type: "hello" }, { timeoutMs: 20 }), /did not answer within 0 s/);
  assert.match(notInstalled("Native host has exited."), /The bridge stopped: Native host has exited\./);
  assert.match(notInstalled(""), /browser-bridge status/);
});

test("a map finds its checkout by link first, then by folder name, and never guesses between two", () => {
  const hello = { repos: [{ key: "k1", name: "live_beats" }, { key: "k2", name: "other" }] };
  const map = { repo: "live_beats" };
  assert.deepEqual(repoFor(hello, {}, "m", map), { key: "k1", why: "name" });
  assert.deepEqual(repoFor(hello, { m: "k2" }, "m", map), { key: "k2", why: "linked" });
  assert.equal(repoFor(hello, { m: "gone" }, "m", map).key, "k1");
  const twins = { repos: [{ key: "a", name: "live_beats" }, { key: "b", name: "live_beats" }] };
  const amb = repoFor(twins, {}, "m", map);
  assert.equal(amb.key, null);
  assert.match(amb.why, /2 registered checkouts are named live_beats/);
  assert.match(repoFor(hello, {}, "m", { repo: "x" }).why, /no registered checkout is named x/);
  assert.match(repoFor({ repos: [] }, {}, "m", map).why, /no checkouts registered/);
  assert.equal(repoFor(null, null, null, map).key, null);
});

test("a clause is named by module, event and head; it opens at its first line", () => {
  const map = fixtureMap();
  const [id] = Object.keys(map.handlers);
  const h = map.handlers[id];
  const ref = clauseRef(h);
  assert.equal(ref.module, h.module);
  assert.equal(ref.event, h.event);
  assert.ok(ref.head.length > 0);
  assert.equal(clauseRef({ module: "M", event: "e" }).head, "(any params)");
  assert.deepEqual(openTarget({ clause: "lib/a/b.ex:35-40" }), { file: "lib/a/b.ex", line: 35 });
  assert.deepEqual(openTarget({ clause: "lib/a.ex:7" }), { file: "lib/a.ex", line: 7 });
  assert.deepEqual(openTarget({ file: "lib/c.ex", line: 3 }), { file: "lib/c.ex", line: 3 });
  assert.equal(openTarget({}), null);
  assert.equal(reportTitle({ module: "AppWeb.SongLive", event: "delete" }, ""), 'Browser report: SongLive handle_event("delete")');
  assert.equal(reportTitle({ module: "AppWeb.SongLive", event: "delete" }, "  fails\non empty  "), 'SongLive handle_event("delete"): fails on empty');
  assert.ok(reportTitle({ module: "M", event: "e" }, "x".repeat(500)).length <= 160);
});

test("drift: a moved checkout, a dirty map, nothing to say, and an unreadable commit", () => {
  const map = { commit: "0123456789abcdef", dirty: false };
  assert.match(driftText({ ok: true, commit: "fedcba9876543210", matches: false }, map), /checkout is at fedcba987654; this map was made from 0123456789ab/);
  assert.equal(driftText({ ok: true, commit: "0123456789abcdef", matches: true }, map), null);
  assert.match(driftText({ ok: true, commit: "0123456789abcdef", matches: true }, { ...map, dirty: true }), /uncommitted changes/);
  assert.match(driftText({ ok: true, commit: null, matches: null }, map), /could not read/);
  assert.match(driftText({ ok: true, commit: "aa", matches: false }, {}), /unknown commit/);
  assert.equal(driftText({ ok: false }, map), null);
  assert.equal(driftText(null, map), null);
});

function memoryLocal() {
  const data = {};
  return {
    data,
    async get(keys) {
      const out = {};
      for (const k of [].concat(keys)) if (k in data) out[k] = JSON.parse(JSON.stringify(data[k]));
      return out;
    },
    async set(obj) { Object.assign(data, JSON.parse(JSON.stringify(obj))); },
  };
}

test("the background handler: off until permitted, then hello, state, open, track and refresh", async () => {
  const local = memoryLocal();
  const stored = [];
  const store = { addMap: async (m) => { stored.push(m); return mapKey(m); } };
  const map = fixtureMap();
  const text = JSON.stringify(map);
  let permitted = false;
  const seen = [];
  const connect = fakeConnect((m) => {
    seen.push(m);
    if (m.type === "hello") return [{ id: m.id, ok: true, version: "11.1.0", protocol: 1, editor: "code", tracker: true, repos: [{ key: "k1", name: "live_beats", root: "/secret" }] }];
    if (m.type === "refresh" && m.repo === "bad") return [{ id: m.id, ok: true, type: "map-chunk", index: 0, count: 1, data: "{not json" }, { id: m.id, ok: true, done: true }];
    if (m.type === "refresh" && m.repo === "wrong") return [{ id: m.id, ok: true, type: "map-chunk", index: 0, count: 1, data: "{}" }, { id: m.id, ok: true, done: true }];
    if (m.type === "refresh" && m.repo === "short") return [{ id: m.id, ok: true, type: "map-chunk", index: 1, count: 2, data: "{}" }, { id: m.id, ok: true, done: true }];
    if (m.type === "refresh" && m.repo === "refused") return [{ id: m.id, ok: false, error: "unknown repository" }];
    if (m.type === "refresh") return [{ id: m.id, ok: true, type: "map-chunk", index: 0, count: 1, data: text }, { id: m.id, ok: true, done: true }];
    return [{ id: m.id, ok: true, echo: m }];
  });
  const handle = makeBridgeHandler({ permitted: async () => permitted, connectNative: connect, local, store, validateMap });
  const off = await handle({ op: "hello" });
  assert.equal(off.ok, false);
  assert.ok(off.off);
  assert.equal(seen.length, 0);
  permitted = true;
  assert.equal((await handle({ op: "hello" })).version, "11.1.0");
  assert.deepEqual(local.data.bridgeHello.repos, [{ key: "k1", name: "live_beats" }]);
  assert.equal(local.data.bridgeHello.editor, "code");
  const st = await handle({ op: "state", repo: "k1", mapCommit: "abc" });
  assert.deepEqual([st.echo.type, st.echo.repo, st.echo.map_commit], ["state", "k1", "abc"]);
  const op = await handle({ op: "open", repo: "k1", file: "lib/a.ex", line: 4, extra: "dropped" });
  assert.deepEqual([op.echo.file, op.echo.line, "extra" in op.echo], ["lib/a.ex", 4, false]);
  const tr = await handle({ op: "track", repo: "k1", module: "M", event: "e", head: "h", title: "t", body: "b", evil: 1 });
  assert.deepEqual(Object.keys(tr.echo).sort(), ["body", "event", "head", "id", "module", "repo", "title", "type"]);
  const fresh = await handle({ op: "refresh", repo: "k1" });
  assert.ok(fresh.ok);
  assert.equal(fresh.key, mapKey(map));
  assert.equal(fresh.triggers, map.triggers.length);
  assert.equal(local.data.mapBridge[fresh.key], "k1");
  assert.equal(stored.length, 1);
  assert.match((await handle({ op: "refresh", repo: "bad" })).error, /not JSON/);
  assert.match((await handle({ op: "refresh", repo: "wrong" })).error, /schema/);
  assert.match((await handle({ op: "refresh", repo: "short" })).error, /incomplete/);
  assert.equal((await handle({ op: "refresh", repo: "refused" })).error, "unknown repository");
  assert.equal(stored.length, 1);
  assert.match((await handle({ op: "nonsense" })).error, /unknown bridge operation/);
});
