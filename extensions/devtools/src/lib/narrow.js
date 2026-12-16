// SPDX-License-Identifier: AGPL-3.0-or-later
//
// What was seen at runtime selects among the map's predictions (design §1.1
// and §5.3).
//
// buildInteractions() pairs each event the browser sent with what came back:
// the phx_reply with the same topic and ref, and the events the server
// pushed on that topic within a short window after it (a broadcast reaches
// the browser this way, through the receivers' handle_info, not in the
// reply).
//
// matchClauses() picks the handle_event clause the payload fits. Elixir
// takes the first clause, in source order, whose pattern matches, so per
// module the first clause whose keys are all present and whose _target list
// fits is the one that ran; a clause with a guard can't be checked from the
// browser, so it is "possible" and the next clause stays possible too.
// Values are never seen, so a literal on any other key can't rule a clause
// out; only key presence and the _target path (field names) can.
//
// matchBranch() picks the path through a clause from the events that came
// back: each branch's events are its own push_events plus what the
// receivers of its broadcasts push.

export const PUSH_WINDOW_MS = 3000;

/** Pair sent events with their replies and the pushes that followed. */
export function buildInteractions(observations) {
  const obs = Array.isArray(observations) ? observations : [];
  const out = [];
  for (let i = 0; i < obs.length; i++) {
    const o = obs[i];
    if (o.kind !== "out") continue;
    const reply = obs.find((r, j) => j > i && r.kind === "reply" && r.topic === o.topic && r.ref === o.ref);
    const pushed = [];
    for (let j = i + 1; j < obs.length; j++) {
      const p = obs[j];
      if (p.topic !== o.topic) continue;
      if (p.kind === "out") break;
      if (p.kind === "push" && p.t - o.t <= PUSH_WINDOW_MS) pushed.push(...p.events);
    }
    out.push({
      t: o.t, topic: o.topic, event: o.event, type: o.type, keys: o.keys || [], target: o.target, cid: o.cid,
      status: reply ? reply.status : null,
      replyEvents: reply ? reply.events : [],
      pushedEvents: pushed,
    });
  }
  return out;
}

/** The _target list a clause head asks for, e.g. ["mp3"] or ["songs", "_", "_"]. */
export function targetPattern(paramsPattern) {
  const m = /"_target"\s*=>\s*\[([^\]]*)\]/.exec(String(paramsPattern || ""));
  if (!m) return null;
  return m[1].split(",").map((s) => s.trim()).filter((s) => s.length).map((s) => {
    const q = /^"([^"]*)"$/.exec(s);
    return q ? q[1] : "_";
  });
}

function fitsTarget(pattern, observed) {
  if (!pattern) return true;
  if (!Array.isArray(observed)) return false;
  if (pattern.length !== observed.length) return false;
  return pattern.every((p, i) => p === "_" || p === observed[i]);
}

/**
 * The clauses the observed payload fits, per module, in source order.
 * @returns {{matched: string[], possible: string[], ruledOut: {id: string, why: string}[]}}
 */
export function matchClauses(map, interaction) {
  const ids = (map.lookup && map.lookup.by_event && map.lookup.by_event[interaction.event]) || [];
  const byModule = new Map();
  for (const id of ids) {
    const h = map.handlers[id];
    if (!h) continue;
    if (!byModule.has(h.module)) byModule.set(h.module, []);
    byModule.get(h.module).push([id, h]);
  }
  const keys = new Set(interaction.keys || []);
  const matched = [];
  const possible = [];
  const ruledOut = [];
  for (const clauses of byModule.values()) {
    clauses.sort((a, b) => a[1].line - b[1].line);
    let settled = false;
    for (const [id, h] of clauses) {
      if (settled) {
        ruledOut.push({ id, why: "an earlier clause already matches" });
        continue;
      }
      const missing = (h.param_keys || []).filter((k) => !keys.has(k));
      if (missing.length) {
        ruledOut.push({ id, why: `the payload has no ${missing.map((k) => `"${k}"`).join(", ")}` });
        continue;
      }
      const tp = targetPattern(h.params_pattern);
      if (!fitsTarget(tp, interaction.target)) {
        ruledOut.push({ id, why: `the changed field ${JSON.stringify(interaction.target || [])} doesn't fit ${JSON.stringify(tp)}` });
        continue;
      }
      if (h.guard) {
        possible.push(id);
        continue;
      }
      matched.push(id);
      settled = true;
    }
  }
  return { matched, possible, ruledOut };
}

/** Each branch's events: its own pushes and its broadcasts' receivers' pushes. */
export function branchEvents(handler) {
  const n = Array.isArray(handler.branches) ? handler.branches.length : 0;
  const sets = Array.from({ length: n }, () => new Set());
  for (const r of handler.replies || []) {
    if (Number.isInteger(r.branch) && r.branch < n) sets[r.branch].add(r.push_event);
  }
  for (const e of handler.effects || []) {
    if (e.kind !== "broadcast" || !Number.isInteger(e.branch) || e.branch >= n) continue;
    for (const rc of e.receivers || []) for (const ev of rc.pushes || []) sets[e.branch].add(ev);
  }
  return sets.map((s) => [...s].sort());
}

/**
 * The branch the events that came back point to, or null.
 * @returns {{index: number, events: string[], strength: "events"|"silence"} | null}
 */
export function matchBranch(handler, interaction) {
  const seen = new Set([...(interaction.replyEvents || []), ...(interaction.pushedEvents || [])]);
  const sets = branchEvents(handler);
  if (sets.length < 2) return null;
  const hits = sets.map((s, i) => [i, s.filter((ev) => seen.has(ev))]).filter(([, evs]) => evs.length);
  if (hits.length === 1) return { index: hits[0][0], events: hits[0][1], strength: "events" };
  if (hits.length === 0 && seen.size === 0) {
    const quiet = sets.map((s, i) => [i, s]).filter(([, s]) => s.length === 0);
    const loud = sets.some((s) => s.length > 0);
    if (quiet.length === 1 && loud) return { index: quiet[0][0], events: [], strength: "silence" };
  }
  return null;
}

/** Everything the pane shows from one interaction. */
export function narrow(map, interaction) {
  if (!interaction) return null;
  const clauses = matchClauses(map, interaction);
  let branch = null;
  const decided = clauses.matched.length === 1 ? clauses.matched[0] : null;
  if (decided) {
    const b = matchBranch(map.handlers[decided], interaction);
    if (b) branch = Object.assign({ handler: decided }, b);
  }
  return {
    event: interaction.event,
    keys: interaction.keys,
    target: interaction.target,
    replies: [...interaction.replyEvents, ...interaction.pushedEvents],
    clauses: clauses.matched,
    possible: clauses.possible,
    ruledOut: clauses.ruledOut,
    clause: decided,
    branch,
  };
}
