// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The background script: Chrome runs it as a service worker and Firefox as
// an event page, and neither keeps it loaded (design §3.3). So it holds
// nothing only in memory: observations go to storage.session, per tab, and
// the observer's registration is rebuilt from the stored site settings each
// time it starts, or when a setting or a permission changes.
//
// What it does:
//   - registers the frame observer (MAIN world) and its relay (ISOLATED
//     world) at document_start on the sites marked "watch frames", and only
//     where permissions.contains confirms the user's grant, checked before
//     every registration instead of remembered;
//   - keeps the last observations per tab, checked again on arrival;
//   - answers the pane and the panel: the latest interaction for an event,
//     and the timeline;
//   - is the one place that talks to the local bridge (lib/bridge.js), and
//     only once the user has granted the optional nativeMessaging
//     permission: a map the bridge rebuilds is checked and stored like one
//     loaded from a file.
// Bundled into a classic script by scripts/build.mjs, so it uses no module
// features at run time. It writes nothing but extension storage; the bridge
// writes for it, on the user's click.

import { originPattern, sanitizeObservation } from "./lib/observe_rules.js";
import { buildInteractions } from "./lib/narrow.js";
import { makeBridgeHandler } from "./lib/bridge.js";
import { makeStore, validateMap } from "./lib/store.js";

const api = globalThis.browser && globalThis.browser.runtime && globalThis.browser.runtime.getBrowserInfo
  ? globalThis.browser : globalThis.chrome;
const MAX_OBS = 300;
const SCRIPT_IDS = ["hg-observer-main", "hg-observer-relay"];
const chains = new Map();
const NATIVE = { permissions: ["nativeMessaging"] };
const bridge = makeBridgeHandler({
  permitted: async () => {
    try { return Boolean(await api.permissions.contains(NATIVE)) && typeof api.runtime.connectNative === "function"; } catch (e) { return false; }
  },
  connectNative: (name) => api.runtime.connectNative(name),
  lastError: () => (api.runtime.lastError ? api.runtime.lastError.message : null),
  local: api.storage.local,
  store: makeStore(api),
  validateMap,
});

function key(tabId) {
  return `obs:${tabId}`;
}

async function readObs(tabId) {
  const got = await api.storage.session.get(key(tabId));
  return got[key(tabId)] || [];
}

function append(tabId, obs) {
  const prev = chains.get(tabId) || Promise.resolve();
  const next = prev.then(async () => {
    const list = await readObs(tabId);
    list.push(obs);
    await api.storage.session.set({ [key(tabId)]: list.slice(-MAX_OBS) });
  }).catch(() => {});
  chains.set(tabId, next);
  return next;
}

async function watchedPatterns() {
  const got = await api.storage.local.get("sites");
  const sites = got.sites || {};
  const patterns = [];
  for (const host of Object.keys(sites)) {
    if (!sites[host] || !sites[host].observe) continue;
    const pattern = originPattern(host);
    let granted = false;
    try { granted = await api.permissions.contains({ origins: [pattern] }); } catch (e) { granted = false; }
    if (granted && !patterns.includes(pattern)) patterns.push(pattern);
  }
  return patterns;
}

async function syncRegistrations() {
  const patterns = await watchedPatterns();
  let existing = [];
  try {
    existing = (await api.scripting.getRegisteredContentScripts({ ids: SCRIPT_IDS })).map((s) => s.id);
  } catch (e) {
    existing = [];
  }
  if (existing.length) await api.scripting.unregisterContentScripts({ ids: existing });
  if (!patterns.length) return;
  await api.scripting.registerContentScripts([
    { id: SCRIPT_IDS[0], js: ["observer_main.js"], matches: patterns, runAt: "document_start", world: "MAIN", allFrames: false },
    { id: SCRIPT_IDS[1], js: ["observer_relay.js"], matches: patterns, runAt: "document_start", allFrames: false },
  ]);
}

async function notify(tabId) {
  try { await api.runtime.sendMessage({ type: "observed", tabId }); } catch (e) { /* no DevTools open */ }
}

api.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || typeof msg.type !== "string") return false;
  if (msg.type === "frame") {
    const tabId = sender && sender.tab ? sender.tab.id : null;
    const obs = sanitizeObservation(Object.assign({}, msg.obs, { source: "hg-observer-v1" }));
    if (tabId == null || !obs) return false;
    append(tabId, obs).then(() => notify(tabId));
    return false;
  }
  if (msg.type === "observed-for" || msg.type === "timeline") {
    readObs(msg.tabId).then((list) => {
      const interactions = buildInteractions(list);
      if (msg.type === "timeline") {
        sendResponse({ ok: true, observations: list, interactions });
      } else {
        const last = interactions.filter((i) => i.event === msg.event).pop() || null;
        sendResponse({ ok: true, interaction: last });
      }
    }, () => sendResponse({ ok: false }));
    return true;
  }
  if (msg.type === "clear-timeline") {
    api.storage.session.remove(key(msg.tabId)).then(() => sendResponse({ ok: true }), () => sendResponse({ ok: false }));
    return true;
  }
  if (msg.type === "bridge") {
    bridge(msg).then(sendResponse, (e) => sendResponse({ ok: false, error: e && e.message ? e.message : String(e) }));
    return true;
  }
  if (msg.type === "observer-sync") {
    syncRegistrations().then(() => sendResponse({ ok: true }), () => sendResponse({ ok: false }));
    return true;
  }
  return false;
});

api.runtime.onInstalled.addListener(() => { syncRegistrations().catch(() => {}); });
api.runtime.onStartup.addListener(() => { syncRegistrations().catch(() => {}); });
api.permissions.onRemoved.addListener(() => { syncRegistrations().catch(() => {}); });
api.tabs.onRemoved.addListener((tabId) => { api.storage.session.remove(key(tabId)).catch(() => {}); });
