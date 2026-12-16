// SPDX-License-Identifier: AGPL-3.0-or-later
//
// A check of the pane's lookup against a real map, without a browser:
//   node scripts/check-map.mjs path/to/ui_map.json
//
// For every trigger the map resolved to a server handler, it builds the
// element facts a browser would show for that trigger (the binding as
// production LiveView renders it, as JSON JS commands; phx-target "#id" as
// written; @myself as a component number; the element's id; and a page URL
// from a route of the LiveView that handles it, or that LiveView's
// live_render id as the root id when no route leads to it) and checks that
// the lookup lands on exactly the trigger's handler clauses.
//
// It checks the lookup's logic against the map. It is not the S1 exit check
// itself, which is selecting each element on a running app in each browser:
// a browser can render things this script assumes (where a shared
// component is used, which LiveView a page is) differently.

import fs from "node:fs";
import { explain } from "../src/lib/lookup.js";

function pathFor(pattern) {
  return pattern.replace(/:[^/]+/g, "x").replace(/\*[^/]*$/, "x");
}

export function factsFor(map, trigger) {
  const handler = map.handlers[trigger.handlers[0]];
  const liveView = map.modules && map.modules[handler.module] && map.modules[handler.module].kind === "live_view"
    ? handler.module
    : (map.modules[trigger.owner] && map.modules[trigger.owner].kind === "live_view" ? trigger.owner : null);
  const route = (map.routes || []).find((r) => r.live_view === liveView);
  let rootId = "phx-main";
  let main = true;
  if (!route && liveView) {
    const ids = Object.entries(map.lookup.by_dom_id).filter(([, m]) => m === liveView).map(([id]) => id);
    rootId = ids.find((id) => !/[-_]/.test(id)) || ids[0] || rootId;
    main = false;
  }
  const attrs = {};
  if (trigger.dom_id) attrs.id = trigger.dom_id;
  if (String(trigger.attribute).startsWith("hook:")) {
    attrs["phx-hook"] = trigger.attribute.slice(5);
  } else {
    const name = String(trigger.attribute).startsWith("phx-") ? trigger.attribute : "phx-click";
    const args = { event: trigger.event };
    if (trigger.target === "@myself") args.target = 1;
    else if (trigger.target) args.target = trigger.target;
    attrs[name] = JSON.stringify([["push", args]]);
  }
  return {
    url: { protocol: "http:", host: "localhost:4000", path: route ? pathFor(route.pattern) : "/unrouted" },
    chain: [{ depth: 0, tag: trigger.tag || "button", attrs }],
    root: { id: rootId, main },
    component: trigger.target === "@myself" ? "1" : null,
    form: null,
    dev_location: null,
    liveview_version: null,
  };
}

export function checkMap(map) {
  const rows = [];
  for (const t of map.triggers) {
    if (t.kind !== "server_event" || !t.handlers || !t.handlers.length) continue;
    const ex = explain(map, factsFor(map, t));
    const got = new Set();
    let confidence = null;
    for (const it of ex.items) if (it.resolution) { it.resolution.handlers.forEach((h) => got.add(h)); confidence = it.resolution.confidence; }
    for (const h of ex.hooks) h.handlers.forEach((x) => got.add(x));
    const want = new Set(t.handlers);
    const ok = got.size === want.size && [...want].every((h) => got.has(h));
    rows.push({ trigger: t.id, event: t.event, at: `${t.file}:${t.line}`, ok, want: [...want], got: [...got], confidence });
  }
  return rows;
}

if (process.argv[1] && process.argv[1].endsWith("check-map.mjs")) {
  const map = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
  const rows = checkMap(map);
  for (const r of rows) {
    console.log(`${r.ok ? "ok  " : "MISS"} ${r.trigger} ${r.event} (${r.at}) ${r.confidence || ""}${r.ok ? "" : `\n     want ${r.want.join(", ")}\n     got  ${r.got.join(", ") || "nothing"}`}`);
  }
  const bad = rows.filter((r) => !r.ok).length;
  console.log(`${rows.length - bad} of ${rows.length} resolved triggers land on their handler clauses`);
  process.exitCode = bad ? 1 : 0;
}
