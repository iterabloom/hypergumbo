// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The settings page: load maps from files, and per-site settings.
//
// A map is read with a file picker (design §9 S1), parsed, checked against
// the schema (lib/store.js validateMap) and stored in storage.local. The
// per-site settings are which map the site uses, whether it is production
// (for the badge), and whether frames are watched there (S2). Watching asks
// the browser for that one site's host permission at the moment the box is
// ticked, since permissions.request needs the click; the background script
// registers the observer only after permissions.contains says yes.
//
// The local bridge (S3) is turned on here too: the optional nativeMessaging
// permission is requested on the click, then the background script asks the
// bridge which checkouts it serves. Each map row can be tied to one of them,
// which the pane needs when two checkouts share a folder name, and each
// checkout has a button that rebuilds its map.

import { api } from "./lib/browser_shim.js";
import { el, clear } from "./lib/dom.js";
import { makeStore, validateMap, MAX_MAP_BYTES } from "./lib/store.js";
import { normalHost } from "./lib/badge.js";
import { originPattern } from "./lib/observe_rules.js";
import { repoFor } from "./lib/bridge.js";

const store = makeStore(api);
const status = document.getElementById("load-status");
const NATIVE = { permissions: ["nativeMessaging"] };
const bridgeStatus = document.getElementById("bridge-status");

async function bridge(op, fields = {}) {
  try {
    return await api.runtime.sendMessage(Object.assign({ type: "bridge", op }, fields));
  } catch (e) {
    return { ok: false, error: e && e.message ? e.message : String(e) };
  }
}

async function bridgeOn() {
  let granted = false;
  try { granted = await api.permissions.request(NATIVE); } catch (e) { granted = false; }
  if (!granted) {
    bridgeStatus.textContent = "The browser did not allow it, so the bridge stays off.";
    return;
  }
  await checkBridge();
}

async function bridgeOff() {
  try { await api.permissions.remove(NATIVE); } catch (e) { /* already off */ }
  await api.storage.local.remove("bridgeHello");
  bridgeStatus.textContent = "The bridge is off. The extension no longer talks to programs on your computer.";
  draw();
}

async function checkBridge() {
  bridgeStatus.textContent = "Asking the bridge…";
  const reply = await bridge("hello");
  if (!reply || !reply.ok) {
    bridgeStatus.textContent = (reply && reply.error) || "The bridge did not answer.";
    draw();
    return;
  }
  const can = [reply.editor ? `open files in ${reply.editor}` : "not open files (no editor was named at install)",
    reply.tracker ? "file tracker reports" : "not file tracker reports (hypergumbo-tracker isn't installed beside it)"];
  bridgeStatus.textContent = `hypergumbo ${reply.version} answered. It can ${can.join(", and ")}.`;
  draw();
}

async function refreshRepo(repo, line) {
  line.textContent = "Rebuilding the map from the checkout; a large repository can take a few minutes…";
  const reply = await bridge("refresh", { repo: repo.key });
  line.textContent = reply && reply.ok
    ? `Loaded ${reply.key}: ${reply.triggers} triggers, ${reply.handlers} handler clauses.`
    : (reply && reply.error) || "The bridge did not answer.";
  draw();
}

function drawBridge(hello) {
  const box = document.getElementById("bridge-repos");
  clear(box);
  if (!hello) return;
  if (!hello.repos.length) {
    box.append(el("p", { class: "muted" }, "The bridge has no checkouts registered. Add one with --repo when you install it."));
    return;
  }
  box.append(el("table", {}, hello.repos.map((r) => {
    const line = el("span", { class: "muted" });
    const refresh = el("button", {}, "Refresh map");
    refresh.addEventListener("click", () => refreshRepo(r, line));
    return el("tr", {}, el("td", { class: "mono" }, r.name), el("td", { class: "muted mono" }, r.key), el("td", {}, refresh), el("td", {}, line));
  })));
}

document.getElementById("bridge-on").addEventListener("click", bridgeOn);
document.getElementById("bridge-off").addEventListener("click", bridgeOff);
document.getElementById("bridge-check").addEventListener("click", checkBridge);

document.getElementById("file").addEventListener("change", async (ev) => {
  const file = ev.target.files && ev.target.files[0];
  if (!file) return;
  if (file.size > MAX_MAP_BYTES) {
    status.textContent = `The file is ${Math.round(file.size / 1e6)} MB; the limit is ${MAX_MAP_BYTES / 1e6} MB.`;
    return;
  }
  let map;
  try {
    map = JSON.parse(await file.text());
  } catch (e) {
    status.textContent = "The file is not valid JSON.";
    return;
  }
  const problems = validateMap(map);
  if (problems.length) {
    status.textContent = problems.join(" ");
    return;
  }
  const key = await store.addMap(map);
  status.textContent = `Loaded ${key}: ${map.triggers.length} triggers, ${Object.keys(map.handlers).length} handler clauses.`;
  ev.target.value = "";
  draw();
});

document.getElementById("add-site").addEventListener("click", async () => {
  const input = document.getElementById("host");
  const host = normalHost(input.value.replace(/^[a-z]+:\/\//i, "").split("/")[0]);
  if (!host) return;
  await store.setSite(host, {});
  input.value = "";
  draw();
});

async function setObserve(host, on, box) {
  const origins = [originPattern(host)];
  if (on) {
    const granted = await api.permissions.request({ origins });
    if (!granted) {
      box.checked = false;
      return;
    }
  }
  await store.setSite(host, { observe: on });
  try { await api.runtime.sendMessage({ type: "observer-sync" }); } catch (e) { /* background asleep: it syncs on wake */ }
}

async function draw() {
  const { mapIndex, defaultMap, sites } = await store.all();
  const extra = await api.storage.local.get(["bridgeHello", "mapBridge"]);
  const hello = extra.bridgeHello || null;
  const links = extra.mapBridge || {};
  drawBridge(hello);
  const maps = document.getElementById("maps");
  clear(maps);
  if (!mapIndex.length) {
    maps.append(el("p", { class: "muted" }, "No maps loaded."));
  } else {
    const rows = mapIndex.map((m) => {
      const def = el("input", { type: "radio", name: "default", checked: m.key === defaultMap });
      def.addEventListener("change", async () => { await store.setDefault(m.key); draw(); });
      const remove = el("button", {}, "Remove");
      remove.addEventListener("click", async () => { await store.removeMap(m.key); draw(); });
      let checkout = el("td");
      if (hello && hello.repos.length) {
        const found = repoFor(hello, links, m.key, { repo: m.repo });
        const pick = el("select", { title: found.key ? "" : found.why }, el("option", { value: "" }, found.key ? "by name" : "none"),
          hello.repos.map((r) => el("option", { value: r.key, selected: links[m.key] === r.key }, `${r.name} (${r.key})`)));
        pick.addEventListener("change", async () => {
          const now = (await api.storage.local.get("mapBridge")).mapBridge || {};
          if (pick.value) now[m.key] = pick.value; else delete now[m.key];
          await api.storage.local.set({ mapBridge: now });
        });
        checkout = el("td", {}, pick);
      }
      return el("tr", {}, el("td", {}, def), el("td", { class: "mono" }, m.key),
        el("td", {}, `${m.triggers} triggers, ${m.handlers} clauses${m.dirty ? ", made from uncommitted code" : ""}`),
        el("td", { class: "muted" }, m.loadedAt.slice(0, 16).replace("T", " ")), checkout, el("td", {}, remove));
    });
    maps.append(el("table", {}, el("tr", {}, el("th", {}, "Default"), el("th", {}, "Map"), el("th", {}, "Size"), el("th", {}, "Loaded"),
      el("th", {}, hello ? "Checkout" : ""), el("th", {})), rows));
  }
  const box = document.getElementById("sites");
  clear(box);
  const hosts = Object.keys(sites).sort();
  if (!hosts.length) {
    box.append(el("p", { class: "muted" }, "No sites yet. Every site uses the default map until you add it here."));
    return;
  }
  const rows = [];
  for (const host of hosts) {
    const s = sites[host];
    const choose = el("select", {}, el("option", { value: "" }, "default map"),
      mapIndex.map((m) => el("option", { value: m.key, selected: s.map === m.key }, m.key)));
    choose.addEventListener("change", async () => { await store.setSite(host, { map: choose.value || null }); });
    const prod = el("input", { type: "checkbox", checked: Boolean(s.production) });
    prod.addEventListener("change", async () => { await store.setSite(host, { production: prod.checked }); });
    const watch = el("input", { type: "checkbox", checked: Boolean(s.observe) });
    watch.addEventListener("change", () => setObserve(host, watch.checked, watch));
    const remove = el("button", {}, "Remove");
    remove.addEventListener("click", async () => {
      const all = await store.all();
      delete all.sites[host];
      await api.storage.local.set({ sites: all.sites });
      try { await api.runtime.sendMessage({ type: "observer-sync" }); } catch (e) { /* see above */ }
      draw();
    });
    rows.push(el("tr", {}, el("td", { class: "mono" }, host), el("td", {}, choose),
      el("td", {}, el("label", {}, prod, " production")), el("td", {}, el("label", {}, watch, " watch frames")), el("td", {}, remove)));
  }
  box.append(el("table", {}, rows));
}

draw();
api.permissions.contains(NATIVE).then((on) => {
  if (on) checkBridge();
  else bridgeStatus.textContent = "The bridge is off.";
}, () => {});
