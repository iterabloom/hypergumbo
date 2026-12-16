// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The rules for what the frame observer may pass on, checked again in the
// extension's own world.
//
// The observer script runs in the page's world (MAIN), where the page can
// see it and could send look-alike messages (design §5.3). So everything it
// posts is treated as untrusted on arrival: sanitizeObservation() keeps only
// the known fields, of the known types, cut to fixed lengths, and drops the
// rest. What survives is the shape the design allows: topic, event name,
// payload KEYS, the changed field's name path (_target), the component
// number, the joined URL path, and the names of events pushed back. Never a
// payload value.

export const SOURCE = "hg-observer-v1";
export const MAX_NAME = 200;
export const MAX_LIST = 64;
const KINDS = new Set(["socket", "join", "out", "reply", "push", "nav"]);

/** The match pattern for one host's pages (ports are not part of a pattern). */
export function originPattern(host) {
  const h = String(host || "").trim().toLowerCase();
  const bracket = h.startsWith("[") ? h.indexOf("]") : -1;
  const hostname = bracket > 0 ? h.slice(0, bracket + 1) : h.split(":")[0];
  return `*://${hostname}/*`;
}

function name(v) {
  return typeof v === "string" && v.length > 0 ? v.slice(0, MAX_NAME) : null;
}

function names(v) {
  if (!Array.isArray(v)) return [];
  return v.map(name).filter((x) => x !== null).slice(0, MAX_LIST);
}

/** A clean copy of one observation, or null if it isn't one. */
export function sanitizeObservation(d) {
  if (!d || typeof d !== "object" || d.source !== SOURCE || !KINDS.has(d.kind)) return null;
  const out = { kind: d.kind, t: Number.isFinite(d.t) ? Math.floor(d.t) : 0, topic: name(d.topic) };
  switch (d.kind) {
    case "socket":
      out.vsn = name(d.vsn);
      out.readable = d.readable === true;
      break;
    case "join":
      out.ref = name(d.ref);
      out.path = name(d.path);
      break;
    case "out":
      out.ref = name(d.ref);
      out.event = name(d.event);
      out.type = name(d.type);
      out.keys = names(d.keys);
      out.target = Array.isArray(d.target) ? names(d.target) : null;
      out.cid = Number.isInteger(d.cid) && d.cid >= 0 ? d.cid : null;
      if (!out.event) return null;
      break;
    case "reply":
      out.ref = name(d.ref);
      out.status = name(d.status);
      out.events = names(d.events);
      break;
    case "push":
      out.events = names(d.events);
      break;
    default: // "nav", the last of KINDS, which was checked above
      out.event = name(d.event);
  }
  return out;
}
