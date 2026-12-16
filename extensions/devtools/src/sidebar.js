// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The "Back end" sidebar pane: what the selected element most likely does
// on the server.
//
// It gets the element's facts from the DevTools page (devtools.js) as a
// message for its own inspected tab, looks them up in the map stored for
// the page's host (lib/store.js), and renders, in this order (design §5.2):
// the environment badge, the plain-language summary, each event with its
// confidence and the reason, the handler clause with file:line, the effects
// under each function that causes them, other people's screens, and the
// buttons. Every string goes on screen through lib/dom.js (textContent).
//
// When the runtime observer (S2) has seen a frame for the selected
// element's event, the background script's narrowing is shown beside the
// clause and branch it selects.
//
// When the local bridge (S3) is on and the map belongs to one of its
// checkouts (lib/bridge.js repoFor), each clause gets "Open in editor" and
// "Send to tracker", and the pane says when the checkout has moved past the
// map's commit. Sending shows the whole report first, editable, and goes
// only on the second click; the body is the Copy-for-AI text without values.

import { api } from "./lib/browser_shim.js";
import { el, clear, copyText } from "./lib/dom.js";
import { explain } from "./lib/lookup.js";
import { summarize, confidenceText, GLOSSARY, listJoin } from "./lib/plain.js";
import { badge } from "./lib/badge.js";
import { buildBundle } from "./lib/bundle.js";
import { makeStore, productionHosts } from "./lib/store.js";
import { narrow } from "./lib/narrow.js";
import { repoFor, openTarget, clauseRef, reportTitle, driftText } from "./lib/bridge.js";

const params = new URLSearchParams(location.search);
const tabId = Number(params.get("tab"));
const root = document.getElementById("root");
const store = makeStore(api);
let current = { facts: null, error: null };
const stateByMap = new Map();

async function bridgeContext(key, map) {
  let on = false;
  try { on = await api.permissions.contains({ permissions: ["nativeMessaging"] }); } catch (e) { on = false; }
  if (!on) return null;
  const got = await api.storage.local.get(["bridgeHello", "mapBridge"]);
  if (!got.bridgeHello) return null;
  const found = repoFor(got.bridgeHello, got.mapBridge || {}, key, map);
  return { hello: got.bridgeHello, repo: found.key, why: found.why };
}

async function bridgeCall(op, fields) {
  try {
    return await api.runtime.sendMessage(Object.assign({ type: "bridge", op }, fields));
  } catch (e) {
    return { ok: false, error: e && e.message ? e.message : String(e) };
  }
}

async function checkoutState(key, map, repo) {
  if (!stateByMap.has(key)) stateByMap.set(key, bridgeCall("state", { repo, mapCommit: map.commit || null }));
  return stateByMap.get(key);
}

function bridgeButtons(id, h, ctx) {
  if (!ctx || !ctx.bridge) return null;
  const { hello, repo, why } = ctx.bridge;
  const status = el("span", { class: "muted" });
  const box = el("div");
  const target = openTarget(h);
  const open = el("button", { disabled: !(repo && hello.editor && target),
    title: !repo ? why : !hello.editor ? "No editor was named when the bridge was installed" : !target ? "The map has no file and line for this clause" : `${target.file}:${target.line}` }, "Open in editor");
  open.addEventListener("click", async () => {
    status.textContent = "Opening…";
    const r = await bridgeCall("open", { repo, file: target.file, line: target.line });
    status.textContent = r && r.ok ? `Opened ${r.opened}.` : (r && r.error) || "The bridge did not answer.";
  });
  const send = el("button", { disabled: !(repo && hello.tracker),
    title: !repo ? why : !hello.tracker ? "hypergumbo-tracker isn't installed beside the bridge" : "Shows the report first" }, "Send to tracker");
  send.addEventListener("click", () => {
    clear(box);
    const title = el("input", { size: 60, maxlength: 160 });
    title.value = reportTitle(h, "");
    const body = el("textarea", { class: "copy-fallback", rows: 12 });
    body.value = ctx.reportBody();
    const go = el("button", {}, "Send this report");
    const cancel = el("button", {}, "Cancel");
    cancel.addEventListener("click", () => clear(box));
    go.addEventListener("click", async () => {
      go.disabled = true;
      status.textContent = "Sending…";
      const r = await bridgeCall("track", Object.assign({ repo, title: title.value, body: body.value }, clauseRef(h)));
      if (r && r.ok) {
        clear(box);
        status.textContent = r.action === "discussed"
          ? `Added to ${r.item}, which already tracks this clause.` : `Filed as ${r.item}.`;
      } else {
        go.disabled = false;
        status.textContent = (r && r.error) || "The bridge did not answer.";
      }
    });
    box.append(el("p", { class: "muted" }, "This goes to the tracker of the checkout as written below. Values from the page are left out; edit anything before sending."),
      el("p", {}, title), body, el("div", { class: "actions" }, go, cancel));
  });
  return [el("div", { class: "actions" }, open, send, status), box];
}

function short(module) {
  return String(module || "").split(".").pop();
}

function errorText(error, facts) {
  if (error === "page_refused") return "The browser doesn't let extensions read this page (a browser page, the extension store, or a file:// page the extension has no access to).";
  if (error === "exception") return "Reading the selected element failed on this page.";
  if (facts && facts.error === "no_element") return "Select an element in the element tree to see what it does on the server.";
  return null;
}

async function observedFor(map, event) {
  try {
    const reply = await api.runtime.sendMessage({ type: "observed-for", tabId, event });
    return reply && reply.ok && reply.interaction ? narrow(map, reply.interaction) : null;
  } catch (e) {
    return null;
  }
}

function effectList(lines) {
  return el("ul", {}, lines.map((e) => el("li", {},
    e.plain, " ", el("span", { class: "muted mono" }, `${e.technical}${e.at ? ` · ${e.at}` : ""}`))));
}

function treeNode(n) {
  const label = [el("code", {}, n.function), " ", el("span", { class: "muted mono" }, n.at || "")];
  if (n.folded) label.push(el("span", { class: "muted" }, ` (not followed further: ${n.foldReason === "recursive" ? "it calls itself" : "too deep"})`));
  return el("li", {}, label, n.effects.length ? effectList(n.effects) : null,
    n.children.length ? el("ul", {}, n.children.map(treeNode)) : null);
}

function handlerCard(id, map, observed, ctx) {
  const h = map.handlers[id];
  if (!h) return el("div", { class: "card" }, `The map has no entry ${id}.`);
  const s = summarize(id, h);
  const card = el("div", { class: "card" });
  let narrowing = null;
  if (observed && observed.clauses && observed.clauses.length) {
    narrowing = observed.clauses.includes(id)
      ? el("p", {}, el("strong", {}, "Seen: "), `the last "${s.event}" frame's payload keys (${observed.keys.join(", ") || "none"}) match this clause.`)
      : el("p", { class: "muted" }, `Seen: the last "${s.event}" frame's payload matched another clause.`);
  }
  // Element.append writes null as the text "null", so absent parts are dropped first.
  card.append(...[
    el("h3", {}, `${short(s.module)} · handle_event("${s.event}")`),
    el("p", { class: "mono muted" }, s.where, s.lifecycleHook ? " · attached to every LiveView with attach_hook" : ""),
    narrowing,
    el("p", {}, s.sentences.join(" ")),
  ].filter(Boolean));
  if (s.paramsPattern) card.append(el("p", { class: "muted" }, "Clause head: ", el("code", {}, s.paramsPattern)));
  if (s.branches.length) {
    const seenBranch = observed && observed.branch && observed.branch.handler === id ? observed.branch.index : null;
    card.append(el("details", { open: seenBranch != null },
      el("summary", {}, `${s.branches.length} possible path${s.branches.length > 1 ? "s" : ""}`),
      el("ul", {}, s.branches.map((b) => el("li", {}, el("code", {}, b.head), el("span", { class: "muted" }, ` lines ${b.lines.join("-")}`),
        seenBranch === b.index ? el("strong", {}, observed.branch.strength === "events"
          ? ` ← seen: the events that came back (${observed.branch.events.join(", ")}) point here`
          : " ← seen: nothing came back, which fits only this path") : null)))));
  }
  if (s.own.length || s.tree.length) {
    card.append(el("details", { open: true }, el("summary", {}, "What it calls and what each call does"),
      s.own.length ? el("p", {}, "In the handler itself:") : null,
      s.own.length ? effectList(s.own) : null,
      s.tree.length ? el("ul", {}, s.tree.map(treeNode)) : null));
  }
  if (s.others.length) {
    card.append(el("p", {}, el("strong", {}, "Affects other people's screens: "),
      `${listJoin(s.others.map((r) => `${short(r.module)} (${r.at})`))} take${s.others.length === 1 ? "s" : ""} the broadcast.`));
  }
  if (s.replies.length) {
    card.append(el("p", {}, "May tell your browser to run: ",
      listJoin(s.replies.map((r) => `"${r.event}"${r.jsReceivers.length ? ` (JS at ${r.jsReceivers.join(", ")})` : ""}`))));
  }
  return card;
}

function glossaryFor(explanation, map, ids) {
  const words = new Set(["LiveView", "handle_event"]);
  for (const it of explanation.items) {
    if (it.target) words.add("phx-target");
    if (it.resolution && it.resolution.module && map.modules && map.modules[it.resolution.module]
      && map.modules[it.resolution.module].kind === "live_component") words.add("LiveComponent");
    if (it.resolution && it.resolution.handlers.some((id) => map.handlers[id] && map.handlers[id].lifecycle_hook)) words.add("attach_hook");
  }
  if (explanation.hooks.length) words.add("hook");
  for (const id of ids) {
    const h = map.handlers[id];
    if (!h) continue;
    if ((h.effects || []).some((e) => e.kind === "broadcast")) words.add("PubSub");
    if ((h.effects || []).some((e) => String(e.kind).startsWith("db_"))) words.add("Ecto");
  }
  words.add("lib/app_web");
  return el("details", {}, el("summary", {}, "Words used here"),
    el("ul", {}, [...words].filter((w) => GLOSSARY[w]).map((w) => el("li", {}, el("strong", {}, w), ": ", GLOSSARY[w]))));
}

async function render() {
  const { facts, error } = current;
  clear(root);
  const problem = errorText(error, facts);
  if (problem || !facts) {
    root.append(el("p", { class: "muted" }, problem || "Select an element to see what it does on the server."));
    return;
  }
  const host = facts.url ? facts.url.host : "";
  const { key, map, sites } = await store.mapFor(host);
  if (!map) {
    const open = el("button", {}, "Load a map…");
    open.addEventListener("click", () => api.runtime.openOptionsPage());
    root.append(
      el("p", {}, el("span", { class: "badge" }, host || "no host")),
      el("p", {}, "No map is loaded for this site. Make one from your code with ", el("code", {}, "hypergumbo ui-map <repo>"), ", then load ui_map.json in the extension's settings."),
      el("div", { class: "actions" }, open));
    return;
  }
  const explanation = explain(map, facts);
  const ids = [];
  for (const it of explanation.items) if (it.resolution) for (const id of [...it.resolution.handlers, ...it.resolution.alsoSees]) if (!ids.includes(id)) ids.push(id);
  for (const h of explanation.hooks) for (const id of h.handlers) if (!ids.includes(id)) ids.push(id);
  const irreversible = ids.some((id) => map.handlers[id] && summarize(id, map.handlers[id]).irreversible);
  const b = badge(host, productionHosts(sites), irreversible);

  root.append(el("p", {},
    el("span", { class: `badge${b.production ? " production" : ""}${b.emphasis ? " emphasis" : ""}` }, b.text),
    el("span", { class: "muted" }, `map ${key}${map.dirty ? " (made from uncommitted code)" : ""}`)));
  if (b.note) root.append(el("p", { class: "drift" }, b.note));
  for (const d of explanation.drift) root.append(el("p", { class: "drift" }, d));
  const ctx = { bridge: await bridgeContext(key, map), reportBody: () => "" };
  if (ctx.bridge && ctx.bridge.repo) {
    const moved = driftText(await checkoutState(key, map, ctx.bridge.repo), map);
    if (moved) {
      const refresh = el("button", {}, "Refresh the map");
      const line = el("span");
      refresh.addEventListener("click", async () => {
        refresh.disabled = true;
        line.textContent = " Rebuilding…";
        const r = await bridgeCall("refresh", { repo: ctx.bridge.repo });
        if (r && r.ok) {
          stateByMap.delete(r.key);
          const { sites: all } = await store.all();
          if (all[host] && all[host].map === key) await store.setSite(host, { map: r.key });
          else await store.setDefault(r.key);
          line.textContent = ` Loaded ${r.key}.`;
        } else {
          refresh.disabled = false;
          line.textContent = ` ${(r && r.error) || "The bridge did not answer."}`;
        }
      });
      root.append(el("p", { class: "drift" }, moved, " ", refresh, line));
    }
  }

  if (!explanation.items.length && !explanation.hooks.length) {
    root.append(el("p", {}, "This element has no LiveView event: nothing on it, on the element around it that takes clicks, or on its form sends anything to the server."));
  }
  const observedByEvent = {};
  for (const it of explanation.items) {
    if (it.event && !(it.event in observedByEvent)) observedByEvent[it.event] = await observedFor(map, it.event);
  }
  for (const it of explanation.items) {
    const head = el("h2", {}, `${it.binding.attribute} `, el("span", { class: "muted" }, `(${it.binding.how})`));
    if (it.kind === "unreadable") {
      root.append(head, el("p", {}, "The attribute holds JS commands the extension can't read."));
      continue;
    }
    if (it.kind === "client_only") {
      root.append(head, el("p", {}, `Runs in your browser only (${listJoin(it.commands)}). Nothing goes to the server.`));
      continue;
    }
    if (it.kind === "navigation") {
      root.append(head, el("p", {}, `Changes the page (${listJoin(it.commands)}). A patch runs handle_params in the same LiveView; navigate loads another LiveView.`));
      continue;
    }
    const r = it.resolution;
    root.append(head,
      el("p", {}, `Sends "${it.event}"${it.target ? ` to ${it.target}` : ""}. `,
        el("span", { class: `conf ${r.confidence}` }, r.confidence), " ", confidenceText(r.confidence)),
      el("ul", { class: "muted" }, r.how.map((x) => el("li", {}, x))));
    if (r.handlers.length > 1 && r.confidence === "low") root.append(el("p", {}, `The page can't tell which of these ${r.handlers.length} receives it; all are shown.`));
    for (const id of r.handlers) root.append(handlerCard(id, map, observedByEvent[it.event], ctx));
    if (r.alsoSees.length) {
      root.append(el("p", { class: "muted" }, "Also sees this event first (attached to every LiveView):"));
      for (const id of r.alsoSees) root.append(handlerCard(id, map, null, ctx));
    }
    if (it.sites.length) {
      root.append(el("p", { class: "muted" }, "Written at: ", it.sites.map((s) => `${s.file}:${s.line}`).join(", ")));
    }
  }
  for (const h of explanation.hooks) {
    root.append(el("h2", {}, `phx-hook ${h.name}`));
    if (!h.known) continue;
    root.append(el("p", {}, `Browser code at ${h.info.defined_at}. It sends ${listJoin((h.info.sends || []).map((x) => `"${x}"`)) || "nothing"} to the server and takes ${listJoin([...new Set(h.info.receives || [])].map((x) => `"${x}"`)) || "nothing"} back.`));
    for (const id of h.handlers) root.append(handlerCard(id, map, null, ctx));
  }

  ctx.reportBody = () => buildBundle({ map, facts, explanation,
    observed: explanation.items.map((it) => it.event && observedByEvent[it.event]).find(Boolean) || null, includeValues: false });
  const includeValues = el("input", { type: "checkbox", id: "values" });
  const copy = el("button", {}, "Copy for my AI");
  const status = el("span", { class: "muted" });
  const fallback = el("div");
  copy.addEventListener("click", async () => {
    const firstSeen = explanation.items.map((it) => it.event && observedByEvent[it.event]).find(Boolean) || null;
    const md = buildBundle({ map, facts, explanation, observed: firstSeen, includeValues: includeValues.checked });
    const how = await copyText(md, fallback);
    status.textContent = how === "copied" ? "Copied." : "Select the text below and copy it.";
  });
  const bridgeNote = ctx.bridge
    ? (ctx.bridge.repo ? null : el("span", { class: "muted" }, `Bridge: ${ctx.bridge.why}.`))
    : el("span", { class: "muted", title: "hypergumbo browser-bridge install, then turn it on in the settings" }, "Open in editor and Send to tracker need the local bridge.");
  root.append(el("div", { class: "actions" }, copy, el("label", {}, includeValues, " include values"), status, bridgeNote), fallback);
  root.append(glossaryFor(explanation, map, ids));
}

api.runtime.onMessage.addListener((msg) => {
  if (!msg || msg.tabId !== tabId) return;
  if (msg.type === "selection") {
    current = { facts: msg.facts, error: msg.error };
    render();
  } else if (msg.type === "observed" && current.facts) {
    render();
  }
});
api.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && current.facts) render();
});
api.runtime.sendMessage({ type: "selection-request", tabId }).catch(() => {});
