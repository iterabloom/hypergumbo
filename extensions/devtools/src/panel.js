// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The "Back end" panel: the timeline of what this page sent and got back
// (S2), and the map's own checks for common mistakes (design §7).
//
// Each line of the timeline reads "you did X → server event Y → handler Z
// → back R" (design §5.3): the observed interaction from the background
// script, with the handler clause narrowed from the payload keys and the
// branch from the events that came back. Observed lines are marked "seen";
// the handler names come from the map ("code"). The checks list events no
// handler takes, handlers nothing triggers, and components nothing renders.

import { api } from "./lib/browser_shim.js";
import { el, clear } from "./lib/dom.js";
import { makeStore, siteSettings } from "./lib/store.js";
import { narrow } from "./lib/narrow.js";
import { listJoin } from "./lib/plain.js";

const tabId = Number(new URLSearchParams(location.search).get("tab"));
const root = document.getElementById("root");
const store = makeStore(api);

function short(module) {
  return String(module || "").split(".").pop();
}

function time(t) {
  return new Date(t).toLocaleTimeString();
}

function interactionRow(map, it) {
  const n = map ? narrow(map, it) : null;
  const did = it.type ? `${it.type} → ` : "";
  const keys = it.keys.length ? ` with ${listJoin(it.keys)}` : "";
  const target = it.target ? `, changed field ${it.target.join(".")}` : "";
  const parts = [el("span", { class: "muted" }, time(it.t), " "), `seen: ${did}sent "${it.event}"${keys}${target}${it.cid != null ? ` to component ${it.cid}` : ""}`];
  if (n && n.clause) {
    const h = map.handlers[n.clause];
    parts.push(` → code: ${short(h.module)} at ${h.clause}`);
    if (n.branch) parts.push(`, path ${n.branch.index + 1}`);
  } else if (n && n.possible.length) {
    parts.push(` → code: one of ${n.possible.length} clauses whose guards the browser can't check`);
  } else if (map) {
    parts.push(" → code: no clause in the map takes this payload");
  }
  const back = [...it.replyEvents, ...it.pushedEvents];
  parts.push(back.length ? ` → back: ${listJoin(back.map((e) => `"${e}"`))}` : it.status ? ` → reply ${it.status}` : "");
  return el("li", {}, parts);
}

function checks(map) {
  const c = map.checks || {};
  const items = [];
  for (const u of c.unhandled_events || []) items.push(el("li", {}, `"${u.event}" is sent at ${u.at || "?"}, but no handle_event takes it: clicking it crashes the LiveView.`));
  for (const u of c.untriggered_handlers || []) items.push(el("li", {}, `${u.handler || u.id || "a handler"} at ${u.at || "?"}: nothing in the templates or hooks sends its event.`));
  for (const u of c.unrendered_components || []) items.push(el("li", {}, `${short(u.module)} (${u.at}): no template renders this component.`));
  return items;
}

async function render() {
  clear(root);
  const page = (await api.storage.session.get(`page:${tabId}`))[`page:${tabId}`] || null;
  const host = page ? page.host : "";
  const { key, map, sites } = await store.mapFor(host);
  const settings = siteSettings(sites, host);
  root.append(el("h2", {}, "Map"));
  if (!map) {
    root.append(el("p", {}, "No map is loaded for this site. Load one in the extension's settings."));
  } else {
    const counts = map.trigger_counts || {};
    root.append(el("p", {}, `${key}: ${map.triggers.length} UI triggers (${Object.entries(counts).map(([k, v]) => `${v} ${k.replace("_", " ")}`).join(", ")}), ${Object.keys(map.handlers).length} handler clauses.`));
    if (map.dirty) root.append(el("p", { class: "drift" }, "The map was made from code with uncommitted changes, so no deployed site runs exactly this code."));
    const found = checks(map);
    root.append(el("h3", {}, "Common mistakes the map checks for"));
    root.append(found.length ? el("ul", {}, found) : el("p", { class: "muted" }, "None found: every sent event has a handler, every handler is sent to, every component is rendered."));
  }
  root.append(el("h2", {}, "What this page sent and got back"));
  if (!settings.observe) {
    root.append(el("p", { class: "muted" }, `Watching frames is off for ${host || "this site"}. Turn it on in the extension's settings, then reload the page.`));
  }
  let reply = null;
  try { reply = await api.runtime.sendMessage({ type: "timeline", tabId }); } catch (e) { reply = null; }
  const obs = reply && reply.ok ? reply.observations : [];
  const sockets = obs.filter((o) => o.kind === "socket");
  if (sockets.some((s) => !s.readable)) {
    root.append(el("p", { class: "drift" }, `This page's LiveView socket uses version ${sockets.find((s) => !s.readable).vsn}, which the extension can't read frames for.`));
  }
  const interactions = reply && reply.ok ? reply.interactions : [];
  if (!interactions.length) {
    root.append(el("p", { class: "muted" }, "Nothing seen yet."));
  } else {
    root.append(el("ul", {}, interactions.slice().reverse().slice(0, 100).map((it) => interactionRow(map, it))));
  }
  if (map) {
    const known = new Set(Object.keys(map.lookup.by_event || {}));
    const unknown = [...new Set(interactions.map((i) => i.event).filter((e) => !known.has(e) && !e.startsWith("lv:") && e !== "allow_upload" && e !== "progress"))];
    for (const e of unknown) root.append(el("p", { class: "drift" }, `This page sends "${e}", which your local code doesn't handle: production may be running different code.`));
  }
  const clearBtn = el("button", {}, "Clear");
  clearBtn.addEventListener("click", async () => { await api.runtime.sendMessage({ type: "clear-timeline", tabId }); render(); });
  const opts = el("button", {}, "Settings");
  opts.addEventListener("click", () => api.runtime.openOptionsPage());
  root.append(el("div", { class: "actions" }, clearBtn, opts));
}

api.runtime.onMessage.addListener((msg) => {
  if (msg && msg.tabId === tabId && msg.type === "observed") render();
});
api.storage.onChanged.addListener((changes, area) => {
  if (area === "local" || (area === "session" && changes[`page:${tabId}`])) render();
});
render();
