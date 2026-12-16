// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Talking to the local bridge, `hypergumbo browser-bridge` (design §9 S3).
//
// The bridge is a native-messaging host: the browser starts it when the
// extension connects and stops it when the port closes. Each request here
// opens its own port and closes it after the last reply, so nothing waits
// on a background script that the browser may unload. A request is a JSON
// object with an id and a type (hello, state, refresh, open, track); the
// replies echo the id. refresh answers with map-chunk replies, each under
// the 1 MB a browser takes from a host, then one reply with done.
//
// Only the background script calls connectNative (it holds the optional
// nativeMessaging permission's API in both browsers); the pages ask it with
// a {type: "bridge"} message. The pure parts are here so node --test covers
// them with a fake port: the request/replies exchange, reassembling the
// chunks, matching a map to a registered repository, naming a handler
// clause for the tracker, and the words shown for the checkout's drift.
//
// The bridge's replies are data from a local program the user installed,
// but they still go on screen only through lib/dom.js, and a map that comes
// back is checked with validateMap like one loaded from a file.

export const HOST_NAME = "io.hypergumbo.bridge";
export const TIMEOUT_MS = { refresh: 300000, default: 30000 };

let nextId = 1;

/**
 * Send one request on a fresh port and collect its replies.
 *
 * @param {(name: string) => object} connectNative  runtime.connectNative
 * @param {object} request  {type, ...fields}; an id is added
 * @param {object} [opts]
 * @param {number} [opts.timeoutMs]
 * @param {() => string|null} [opts.lastError]  why a port closed (Chrome's runtime.lastError)
 * @returns {Promise<{final: object, chunks: object[]}>}  the last reply and any map chunks
 */
export function call(connectNative, request, opts = {}) {
  const id = nextId++;
  const timeoutMs = opts.timeoutMs || TIMEOUT_MS[request.type] || TIMEOUT_MS.default;
  return new Promise((resolve, reject) => {
    let port;
    let settled = false;
    const chunks = [];
    const finish = (err, value) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      try { port.disconnect(); } catch (e) { /* already closed */ }
      if (err) reject(err); else resolve(value);
    };
    const timer = setTimeout(() => finish(new Error(`the bridge did not answer within ${Math.round(timeoutMs / 1000)} s`)), timeoutMs);
    try {
      port = connectNative(HOST_NAME);
    } catch (e) {
      clearTimeout(timer);
      settled = true;
      reject(new Error(notInstalled(e && e.message)));
      return;
    }
    port.onMessage.addListener((reply) => {
      if (!reply || typeof reply !== "object" || reply.id !== id) return;
      if (reply.ok && reply.type === "map-chunk") {
        chunks.push(reply);
        return;
      }
      finish(null, { final: reply, chunks });
    });
    port.onDisconnect.addListener((p) => {
      const why = (p && p.error && p.error.message) || (opts.lastError && opts.lastError()) || "";
      finish(new Error(notInstalled(why)));
    });
    port.postMessage(Object.assign({}, request, { id }));
  });
}

/** The sentence for a port that closed before answering. */
export function notInstalled(why) {
  const text = String(why || "").trim();
  // Chrome says "Access to the specified native messaging host is forbidden."
  // for a manifest that doesn't list this extension, so that test comes first.
  if (/forbidden|not allowed/i.test(text)) {
    return "The bridge refused this extension. Install it again with this extension's id (--extension-id).";
  }
  if (/not found|no such native|not registered|specified native messaging host/i.test(text)) {
    return "The bridge is not installed for this browser. Run: hypergumbo browser-bridge install --browser <yours> --repo <your checkout>";
  }
  return text ? `The bridge stopped: ${text}` : "The bridge stopped without answering. Run hypergumbo browser-bridge status to check it.";
}

/** The map text from refresh's chunks, or an Error when a chunk is missing. */
export function joinChunks(chunks) {
  if (!chunks.length) throw new Error("the bridge sent no map");
  const count = chunks[0].count;
  const parts = Array.from({ length: Number.isInteger(count) && count > 0 ? count : 0 }, () => undefined);
  for (const c of chunks) {
    if (c.count !== count || !Number.isInteger(c.index) || c.index < 0 || c.index >= count || typeof c.data !== "string") {
      throw new Error("the bridge sent a malformed map chunk");
    }
    parts[c.index] = c.data;
  }
  if (!parts.length) throw new Error("the bridge sent a malformed map chunk");
  if (parts.some((p) => p === undefined)) throw new Error("the bridge's map arrived incomplete");
  return parts.join("");
}

/**
 * Which registered repository a map belongs to.
 *
 * A map the bridge built is remembered by key (links[mapKey]); a map loaded
 * from a file is matched by its repository's folder name, which is what
 * both the map's "repo" and the bridge's repo names are. Two registered
 * repositories with that name make the match ambiguous, and nothing is
 * guessed: the settings page asks.
 *
 * @returns {{key: string|null, why: string}}
 */
export function repoFor(hello, links, mapKey, map) {
  const repos = (hello && Array.isArray(hello.repos)) ? hello.repos : [];
  const linked = links && mapKey ? links[mapKey] : null;
  if (linked && repos.some((r) => r.key === linked)) return { key: linked, why: "linked" };
  const named = repos.filter((r) => map && r.name === map.repo);
  if (named.length === 1) return { key: named[0].key, why: "name" };
  if (named.length > 1) return { key: null, why: `${named.length} registered checkouts are named ${map.repo}; pick one in the settings` };
  return { key: null, why: repos.length ? `no registered checkout is named ${map && map.repo}` : "the bridge has no checkouts registered" };
}

/** The fields the bridge uses to file one item per handler clause. */
export function clauseRef(handler) {
  return {
    module: String(handler.module || ""),
    event: String(handler.event || ""),
    head: handler.params_pattern ? String(handler.params_pattern) : "(any params)",
  };
}

/** Where to open a handler: its clause's file and first line. */
export function openTarget(handler) {
  const where = String(handler.clause || "");
  const m = /^(.*):(\d+)(?:-\d+)?$/.exec(where);
  if (m) return { file: m[1], line: Number(m[2]) };
  if (handler.file && Number.isInteger(handler.line) && handler.line > 0) return { file: String(handler.file), line: handler.line };
  return null;
}

/** The report title for a clause, kept short and plain. */
export function reportTitle(handler, note) {
  const mod = String(handler.module || "").split(".").pop();
  const lead = `${mod} handle_event("${handler.event}")`;
  const extra = String(note || "").replace(/\s+/g, " ").trim();
  return (extra ? `${lead}: ${extra}` : `Browser report: ${lead}`).slice(0, 160);
}

/** What to say about the checkout against the map's commit; null when nothing needs saying. */
export function driftText(state, map) {
  if (!state || !state.ok) return null;
  const head = state.commit ? String(state.commit).slice(0, 12) : null;
  const built = map && map.commit ? String(map.commit).slice(0, 12) : null;
  if (!head) return "The bridge could not read the checkout's commit.";
  if (state.matches === false) return `Your checkout is at ${head}; this map was made from ${built || "an unknown commit"}. Refresh the map to see the code as it is now.`;
  if (state.matches === true && map && map.dirty) return `This map was made from ${head} with uncommitted changes.`;
  return null;
}

/**
 * The background script's side: one async function answering the pages'
 * {type: "bridge", op, ...} messages. Its dependencies are passed in so the
 * tests run it without a browser.
 *
 * @param {object} deps
 * @param {() => Promise<boolean>} deps.permitted  is nativeMessaging granted
 * @param {(name: string) => object} deps.connectNative
 * @param {() => string|null} [deps.lastError]
 * @param {object} deps.local  storage.local
 * @param {object} deps.store  lib/store.js makeStore(api)
 * @param {(map: object) => string[]} deps.validateMap
 * @param {object} [deps.timeouts]
 */
export function makeBridgeHandler(deps) {
  const send = async (request) => {
    const { final, chunks } = await call(deps.connectNative, request, {
      lastError: deps.lastError, timeoutMs: deps.timeouts && deps.timeouts[request.type],
    });
    return { final, chunks };
  };
  return async function handle(msg) {
    if (!(await deps.permitted())) {
      return { ok: false, off: true, error: "The bridge is off. Turn it on in the extension's settings." };
    }
    const op = msg.op;
    if (op === "hello") {
      const { final } = await send({ type: "hello" });
      if (final.ok) {
        await deps.local.set({ bridgeHello: {
          version: final.version, protocol: final.protocol, editor: final.editor || null, tracker: Boolean(final.tracker),
          repos: (final.repos || []).map((r) => ({ key: String(r.key), name: String(r.name) })), checkedAt: new Date().toISOString(),
        } });
      }
      return final;
    }
    if (op === "state") {
      return (await send({ type: "state", repo: msg.repo, map_commit: msg.mapCommit || null })).final;
    }
    if (op === "open") {
      return (await send({ type: "open", repo: msg.repo, file: msg.file, line: msg.line })).final;
    }
    if (op === "track") {
      const fields = ["module", "event", "head", "title", "body"];
      const request = { type: "track", repo: msg.repo };
      for (const f of fields) request[f] = msg[f];
      return (await send(request)).final;
    }
    if (op === "refresh") {
      const { final, chunks } = await send({ type: "refresh", repo: msg.repo });
      if (!final.ok) return final;
      let map;
      try {
        map = JSON.parse(joinChunks(chunks));
      } catch (e) {
        return { ok: false, error: e instanceof SyntaxError ? "the bridge sent a map that is not JSON" : e.message };
      }
      const problems = deps.validateMap(map);
      if (problems.length) return { ok: false, error: problems.join(" ") };
      const key = await deps.store.addMap(map);
      const links = (await deps.local.get("mapBridge")).mapBridge || {};
      links[key] = String(msg.repo);
      await deps.local.set({ mapBridge: links });
      return { ok: true, key, triggers: map.triggers.length, handlers: Object.keys(map.handlers).length };
    }
    return { ok: false, error: `unknown bridge operation ${String(op).slice(0, 40)}` };
  };
}
