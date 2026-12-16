// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The frame observer: runs in the page's own world (MAIN) at document_start,
// only on sites the user turned it on for (design §5.3).
//
// It wraps the WebSocket constructor so that a socket opened with a Phoenix
// "vsn" query parameter gets a passive "message" listener, and wraps
// WebSocket.prototype.send so that frames sent on such a socket are read
// before they go. Every frame is passed on unchanged: the observer never
// edits, delays, drops or resends anything, and any error inside it is
// swallowed so the page can't break because of it.
//
// From each frame it posts (window.postMessage, same origin) only:
//   - outgoing "event": the event name, the payload type, the payload's KEYS
//     (a form's url-encoded field names reduced to their top-level key), the
//     changed field's name path (_target), and the component number (cid);
//   - outgoing "phx_join": the joined URL's path, without the query;
//   - incoming "phx_reply": status and the names of events pushed back;
//   - incoming "diff": the names of events pushed;
//   - incoming redirects and patches: the event name.
// Never a value. Phoenix serializer versions 1 (objects) and 2 (arrays) are
// read; any other version is reported once as unreadable and not parsed.
// The page can see this script and could post look-alike messages; the
// relay in the extension's own world checks every message again.

(() => {
  "use strict";
  const FLAG = "__hypergumboObserver";
  if (window[FLAG]) return;
  try {
    Object.defineProperty(window, FLAG, { value: true });
  } catch (e) {
    return;
  }
  const Native = window.WebSocket;
  if (typeof Native !== "function" || !Native.prototype) return;
  const SOURCE = "hg-observer-v1";
  const MAX = 200;
  const MAX_LIST = 64;
  const origin = window.location.origin;
  const post = window.postMessage.bind(window);
  const tracked = new WeakMap();
  let budget = 200;
  let budgetAt = 0;

  function emit(o) {
    const now = Date.now();
    if (now - budgetAt > 1000) {
      budget = 200;
      budgetAt = now;
    }
    if (budget-- <= 0) return;
    o.source = SOURCE;
    o.t = now;
    try { post(o, origin); } catch (e) { /* never break the page */ }
  }

  const name = (v) => (typeof v === "string" && v ? v.slice(0, MAX) : null);
  const ref = (v) => (v == null ? null : name(String(v)));

  function vsnOf(url) {
    try {
      return new URL(String(url), window.location.href).searchParams.get("vsn");
    } catch (e) {
      return null;
    }
  }

  function decode(data) {
    if (typeof data !== "string") return null;
    let m;
    try { m = JSON.parse(data); } catch (e) { return null; }
    if (Array.isArray(m) && m.length === 5) return { ref: m[1], topic: m[2], event: m[3], payload: m[4] };
    if (m && typeof m === "object" && typeof m.topic === "string" && typeof m.event === "string") return m;
    return null;
  }

  // "songs[0][title]" -> ["songs", "0", "title"]
  function fieldPath(field) {
    const parts = [];
    const re = /([^[\]]+)/g;
    let m;
    while ((m = re.exec(String(field))) && parts.length < MAX_LIST) parts.push(m[1].slice(0, MAX));
    return parts;
  }

  function payloadKeys(p) {
    const keys = [];
    let target = null;
    const add = (k) => {
      const top = fieldPath(k)[0];
      if (top && !keys.includes(top) && keys.length < MAX_LIST) keys.push(top);
    };
    if (typeof p.value === "string") {
      let params;
      try { params = new URLSearchParams(p.value); } catch (e) { params = null; }
      if (params) {
        for (const [k, v] of params) {
          add(k);
          if (k === "_target") target = fieldPath(v);
        }
      }
    } else if (p.value && typeof p.value === "object" && !Array.isArray(p.value)) {
      for (const k of Object.keys(p.value)) add(k);
    }
    return { keys, target };
  }

  function eventNames(holder) {
    const e = holder && holder.e;
    if (!Array.isArray(e)) return [];
    return e.map((x) => (Array.isArray(x) ? name(x[0]) : null)).filter(Boolean).slice(0, MAX_LIST);
  }

  function onOut(data) {
    const msg = decode(data);
    if (!msg) return;
    const p = msg.payload && typeof msg.payload === "object" ? msg.payload : {};
    if (msg.event === "event") {
      const { keys, target } = payloadKeys(p);
      emit({ kind: "out", topic: name(msg.topic), ref: ref(msg.ref), event: name(p.event), type: name(p.type),
        keys, target, cid: Number.isInteger(p.cid) ? p.cid : null });
    } else if (msg.event === "phx_join" && typeof p.url === "string") {
      let path = null;
      try { path = new URL(p.url, window.location.href).pathname; } catch (e) { path = null; }
      emit({ kind: "join", topic: name(msg.topic), ref: ref(msg.ref), path: name(path) });
    }
  }

  function onIn(data) {
    const msg = decode(data);
    if (!msg) return;
    const p = msg.payload && typeof msg.payload === "object" ? msg.payload : {};
    if (msg.event === "phx_reply") {
      const r = p.response && typeof p.response === "object" ? p.response : {};
      const events = eventNames(r.diff).concat(eventNames(r), eventNames(r.rendered));
      emit({ kind: "reply", topic: name(msg.topic), ref: ref(msg.ref), status: name(p.status), events });
    } else if (msg.event === "diff") {
      const events = eventNames(p);
      if (events.length) emit({ kind: "push", topic: name(msg.topic), events });
    } else if (msg.event === "redirect" || msg.event === "live_redirect" || msg.event === "live_patch") {
      emit({ kind: "nav", topic: name(msg.topic), event: msg.event });
    }
  }

  const handler = {
    construct(target, args, newTarget) {
      const ws = Reflect.construct(target, args, newTarget);
      try {
        const vsn = vsnOf(args[0]);
        if (vsn) {
          const readable = /^[12]\./.test(vsn);
          emit({ kind: "socket", vsn: name(vsn), readable });
          if (readable) {
            tracked.set(ws, vsn);
            ws.addEventListener("message", (ev) => {
              try { onIn(ev.data); } catch (e) { /* never break the page */ }
            });
          }
        }
      } catch (e) { /* never break the page */ }
      return ws;
    },
  };
  const nativeSend = Native.prototype.send;
  try {
    Native.prototype.send = function send(data) {
      try {
        if (tracked.has(this)) onOut(data);
      } catch (e) { /* never break the page */ }
      return nativeSend.apply(this, arguments);
    };
    window.WebSocket = new Proxy(Native, handler);
  } catch (e) { /* a page that froze WebSocket: observe nothing */ }
})();
