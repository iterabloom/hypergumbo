// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The relay: runs in the extension's own (ISOLATED) world on the same pages
// as the frame observer, and is the only path from it to the extension.
//
// The observer posts to the window, where the page could post too, so the
// relay accepts only messages from this same window and passes each one
// through sanitizeObservation() before sending it on. Bundled into a
// classic script by scripts/build.mjs, because content scripts can't be
// ES modules.

import { sanitizeObservation } from "./lib/observe_rules.js";

const runtime = (globalThis.browser || globalThis.chrome).runtime;

window.addEventListener("message", (ev) => {
  if (ev.source !== window) return;
  const obs = sanitizeObservation(ev.data);
  if (!obs) return;
  try {
    const sent = runtime.sendMessage({ type: "frame", obs });
    if (sent && typeof sent.catch === "function") sent.catch(() => {});
  } catch (e) {
    // The extension was reloaded: this page's relay is orphaned until reload.
  }
});
