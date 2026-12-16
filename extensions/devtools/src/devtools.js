// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The DevTools page: adds the "Back end" sidebar pane beside the element
// tree (Elements in Chrome, Inspector in Firefox) and the "Back end" panel.
//
// The pane is an extension page set with setPage (design §3.3), so it can
// scroll inside whatever height it is given; Firefox has no setHeight. The
// inspected tab's id goes into the page's query string, so the pane can
// tell its own selection messages from another DevTools window's.
//
// On each selection change this page reads the element's facts itself and
// sends them to the pane as well, because whether a sidebar page can use
// the devtools API itself is not something both browsers document. The
// pane uses whichever arrives; both carry the same facts.

import { api } from "./lib/browser_shim.js";
import { FACTS_EXPRESSION } from "./lib/element_facts.js";

const tabId = api.devtools.inspectedWindow.tabId;

async function readSelection() {
  let facts;
  let error = null;
  try {
    const [result, exceptionInfo] = await api.devtools.inspectedWindow.eval(FACTS_EXPRESSION);
    if (exceptionInfo && (exceptionInfo.isException || exceptionInfo.isError)) {
      error = exceptionInfo.isError ? "page_refused" : "exception";
    } else {
      facts = result;
    }
  } catch (e) {
    error = "page_refused";
  }
  try {
    await api.runtime.sendMessage({ type: "selection", tabId, facts: facts || null, error });
  } catch (e) {
    // No pane is open to receive it; nothing to do.
  }
}

// The panel needs the inspected page's host to pick the map; it reads it
// from storage.session, written here at start and after each navigation.
async function notePage() {
  try {
    const [loc] = await api.devtools.inspectedWindow.eval("({ host: location.host, path: location.pathname })");
    if (loc && typeof loc.host === "string") {
      await api.storage.session.set({ [`page:${tabId}`]: { host: loc.host.slice(0, 300), path: String(loc.path).slice(0, 2000) } });
    }
  } catch (e) {
    // A page the browser doesn't let extensions read.
  }
}

async function main() {
  notePage();
  if (api.devtools.network && api.devtools.network.onNavigated) api.devtools.network.onNavigated.addListener(() => { notePage(); readSelection(); });
  const panels = api.devtools.panels;
  if (panels.elements && panels.elements.createSidebarPane) {
    const pane = await panels.elements.createSidebarPane("Back end");
    pane.setPage(`sidebar.html?tab=${encodeURIComponent(String(tabId))}`);
    panels.elements.onSelectionChanged.addListener(readSelection);
  }
  await panels.create("Back end", "icons/icon-48.png", `panel.html?tab=${encodeURIComponent(String(tabId))}`);
  api.runtime.onMessage.addListener((msg) => {
    if (msg && msg.type === "selection-request" && msg.tabId === tabId) readSelection();
  });
}

main();
