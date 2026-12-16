// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The only way the extension's pages put text on screen.
//
// Text from the page and from the map is untrusted (design §8): an id or a
// branch condition could hold markup. Every node is built with
// createElement and textContent; no page here sets innerHTML. el() takes a
// tag, an attribute object (only plain attributes and "class"; event
// handlers are attached by the caller with addEventListener), and children,
// where a string child becomes a text node.

export function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) throw new Error("attach handlers with addEventListener");
    node.setAttribute(k === "className" ? "class" : k, v === true ? "" : String(v));
  }
  for (const c of children.flat()) {
    if (c == null || c === false) continue;
    node.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
  }
  return node;
}

export function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

/** Copy text: the clipboard API first, then a selected textarea. */
export async function copyText(text, fallbackHost) {
  try {
    await navigator.clipboard.writeText(text);
    return "copied";
  } catch (e) {
    const area = el("textarea", { class: "copy-fallback", readonly: true, rows: 12 });
    area.value = text;
    clear(fallbackHost);
    fallbackHost.appendChild(area);
    area.focus();
    area.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (e2) { ok = false; }
    return ok ? "copied" : "select";
  }
}
