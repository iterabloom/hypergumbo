// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The environment badge: the one judgement the extension makes (design §8),
// because it is about what the tool can see, not about the user or the data.
//
// The host is always shown. A host the user marked as production gets a
// persistent "production: host" badge. Emphasis (not alarm) is added only
// when both hold: the page is marked production, and the inspected
// element's effects include an irreversible write, a delete, an external
// program or a broadcast to other users. The wording describes; it never
// tells the user what to do.

/** Lower-case host without a trailing dot, for comparing with settings. */
export function normalHost(host) {
  return String(host || "").trim().toLowerCase().replace(/\.$/, "");
}

/**
 * @param {string} host  the inspected page's host (with port, if any)
 * @param {string[]} productionHosts  hosts the user marked as production
 * @param {boolean} irreversible  whether the element's effects include one
 */
export function badge(host, productionHosts, irreversible) {
  const h = normalHost(host);
  const marked = (Array.isArray(productionHosts) ? productionHosts : []).map(normalHost);
  const production = h !== "" && marked.includes(h);
  const emphasis = production && Boolean(irreversible);
  let text = h ? h : "no host";
  if (production) text = `production: ${h}`;
  let note = null;
  if (emphasis) note = "This element's handler can change data or other people's pages, and this site is marked as production.";
  return { host: h, production, emphasis, text, note };
}
