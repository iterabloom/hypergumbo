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

import { api } from "./lib/browser_shim.js";
import { el, clear } from "./lib/dom.js";
import { makeStore, validateMap, MAX_MAP_BYTES } from "./lib/store.js";
import { normalHost } from "./lib/badge.js";
import { originPattern } from "./lib/observe_rules.js";

const store = makeStore(api);
const status = document.getElementById("load-status");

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
      return el("tr", {}, el("td", {}, def), el("td", { class: "mono" }, m.key),
        el("td", {}, `${m.triggers} triggers, ${m.handlers} clauses${m.dirty ? ", made from uncommitted code" : ""}`),
        el("td", { class: "muted" }, m.loadedAt.slice(0, 16).replace("T", " ")), el("td", {}, remove));
    });
    maps.append(el("table", {}, el("tr", {}, el("th", {}, "Default"), el("th", {}, "Map"), el("th", {}, "Size"), el("th", {}, "Loaded"), el("th", {})), rows));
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
