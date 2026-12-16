// SPDX-License-Identifier: AGPL-3.0-or-later
//
// One promise-based API for the parts of the WebExtension API the extension
// uses, in Chrome and in Firefox.
//
// The design (§3.3) says to write the code to browser.* with promises and
// ship the WebExtension polyfill. This file does the same job for the few
// calls the extension makes, without vendoring a third-party file:
//
// - Firefox has browser.* with promises everywhere, and it is used as is.
//   Firefox is recognised by runtime.getBrowserInfo, which only it has.
// - Chrome: runtime, storage, permissions, scripting and tabs return
//   promises in Manifest V3 when no callback is passed, so they are used as
//   is. The devtools.* calls took callbacks until Chrome 152, and browser.*
//   is switched off for extensions with a DevTools page before that, so
//   those calls are wrapped here, always in their callback form, which
//   every Chrome version from 121 accepts.
//
// inspectedWindow.eval resolves to [result, exceptionInfo] in both, the form
// Firefox uses.

const g = globalThis;

function isFirefox() {
  return Boolean(g.browser && g.browser.runtime && typeof g.browser.runtime.getBrowserInfo === "function");
}

function wrapChromeDevtools(dt) {
  if (!dt) return undefined;
  const panels = dt.panels;
  return {
    inspectedWindow: {
      get tabId() { return dt.inspectedWindow.tabId; },
      eval: (expression) => new Promise((resolve) => {
        dt.inspectedWindow.eval(expression, (result, exceptionInfo) => resolve([result, exceptionInfo]));
      }),
    },
    panels: panels && {
      create: (title, icon, page) => new Promise((resolve) => panels.create(title, icon, page, resolve)),
      elements: panels.elements && {
        createSidebarPane: (title) => new Promise((resolve) => panels.elements.createSidebarPane(title, resolve)),
        onSelectionChanged: panels.elements.onSelectionChanged,
      },
      get themeName() { return panels.themeName; },
    },
    network: dt.network,
  };
}

function build() {
  if (isFirefox()) return g.browser;
  const c = g.chrome;
  if (!c || !c.runtime) return null;
  return {
    runtime: c.runtime,
    storage: c.storage,
    permissions: c.permissions,
    scripting: c.scripting,
    tabs: c.tabs,
    devtools: wrapChromeDevtools(c.devtools),
  };
}

export const api = build();
export const firefox = isFirefox();
