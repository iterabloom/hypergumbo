// SPDX-License-Identifier: AGPL-3.0-or-later
//
// What the extension reads about the selected element, and how it reads
// the LiveView bindings it finds there.
//
// The DevTools pane runs FACTS_EXPRESSION in the inspected page with
// devtools.inspectedWindow.eval (no options: Firefox supports none). It
// reads a fixed, small set of facts about $0 and its ancestors and nothing
// else on the page: the phx-* attributes, id, the closest LiveView root and
// component, dev-build source annotations, the URL path, and the LiveView
// version if the page exposes one. Every string is cut to a fixed length,
// and the result is plain JSON, because Chrome serializes the eval result
// as JSON and Firefox structured-clones it.
//
// Production LiveView renders JS commands as JSON in the attribute, e.g.
// phx-click='[["push",{"event":"play_pause"}]]'; a plain name is an event.
// parseBinding turns either form into the pushes, navigations and
// browser-only commands it holds.

export const MAX_ATTR = 2000;
export const MAX_ANCESTORS = 40;

// Kept as source text: it runs in the page, not here. It must not use any
// variable from this module.
export const FACTS_EXPRESSION = `(() => {
  const MAX = ${MAX_ATTR}, DEPTH = ${MAX_ANCESTORS};
  const el = typeof $0 !== "undefined" ? $0 : null;
  if (!el || el.nodeType !== 1) return { error: "no_element" };
  const cut = (v) => (typeof v === "string" ? v.slice(0, MAX) : null);
  const pick = (node) => {
    const attrs = {};
    for (const a of Array.from(node.attributes || [])) {
      const n = a.name;
      if (n.startsWith("phx-") || n === "id" || n.startsWith("data-phx-") || n === "data-drop"
          || (n.startsWith("data-") && n.length < 40 && node.hasAttribute("phx-hook"))) {
        attrs[n] = cut(a.value);
      }
    }
    return { tag: node.tagName.toLowerCase(), attrs };
  };
  const chain = [];
  let node = el;
  for (let i = 0; node && node.nodeType === 1 && i < DEPTH; i++, node = node.parentElement) {
    const p = pick(node);
    if (i === 0 || Object.keys(p.attrs).length) chain.push(Object.assign({ depth: i }, p));
  }
  const root = el.closest("[data-phx-session],[data-phx-main],[data-phx-root-id]");
  const comp = el.closest("[data-phx-component]");
  const form = el.closest("form");
  const loc = (() => {
    let n = el;
    for (let i = 0; n && i < DEPTH; i++, n = n.parentElement) {
      const v = n.getAttribute && n.getAttribute("data-phx-loc");
      if (v) return cut(v);
      let s = n.previousSibling;
      for (let k = 0; s && k < 6; k++, s = s.previousSibling) {
        if (s.nodeType === 8 && /^\\s*<[^>]+>\\s+\\S+:\\d+/.test(s.nodeValue)) return cut(s.nodeValue.trim());
      }
    }
    return null;
  })();
  let version = null;
  try {
    const ls = window.liveSocket;
    if (ls && typeof ls.version === "function") version = cut(String(ls.version()));
  } catch (e) { version = null; }
  return {
    url: { protocol: location.protocol, host: cut(location.host), path: cut(location.pathname) },
    chain,
    root: root ? { id: cut(root.id), main: root.hasAttribute("data-phx-main") } : null,
    component: comp ? cut(comp.getAttribute("data-phx-component")) : null,
    form: form ? pick(form) : null,
    dev_location: loc,
    liveview_version: version,
  };
})()`;

/**
 * The events, navigations and browser-only commands in one binding value.
 * @param {string} value  the attribute value as the page renders it
 * @returns {{pushes: {event: string, target: string|null}[], navigations: string[],
 *            clientOnly: string[], unreadable: boolean}}
 */
export function parseBinding(value) {
  const out = { pushes: [], navigations: [], clientOnly: [], unreadable: false };
  if (typeof value !== "string") return out;
  const v = value.trim();
  if (!v) return out;
  if (!v.startsWith("[")) {
    out.pushes.push({ event: v, target: null });
    return out;
  }
  let ops;
  try {
    ops = JSON.parse(v);
  } catch {
    out.unreadable = true;
    return out;
  }
  // A value starting with "[" that parses is always an array.
  for (const op of ops) {
    if (!Array.isArray(op) || typeof op[0] !== "string") continue;
    const [kind, args] = op;
    const a = args && typeof args === "object" ? args : {};
    if (kind === "push") {
      if (typeof a.event === "string" && a.event) out.pushes.push({ event: a.event, target: a.target == null ? null : String(a.target) });
    } else if (kind === "navigate" || kind === "patch") {
      out.navigations.push(kind);
    } else {
      out.clientOnly.push(kind);
    }
  }
  return out;
}

/** The event-binding attributes LiveView acts on (the "phx-" prefix removed). */
export const EVENT_BINDINGS = new Set([
  "click", "click-away", "capture-click", "submit", "change", "blur", "focus",
  "window-blur", "window-focus", "keydown", "keyup", "window-keydown", "window-keyup",
  "viewport-top", "viewport-bottom",
]);

/**
 * The bindings that apply to the selected element: its own, the closest
 * ancestor's phx-click (clicks bubble to it), and its form's phx-change and
 * phx-submit. Each comes with the phx-target written beside it.
 */
export function effectiveBindings(facts) {
  const found = [];
  const seen = new Set();
  const add = (node, name, how) => {
    const key = `${node.depth ?? "form"}|${name}`;
    if (seen.has(key)) return;
    seen.add(key);
    found.push({
      attribute: name,
      value: node.attrs[name],
      target: node.attrs["phx-target"] ?? null,
      tag: node.tag,
      id: node.attrs.id ?? null,
      depth: node.depth ?? null,
      how,
    });
  };
  const chain = Array.isArray(facts && facts.chain) ? facts.chain : [];
  const self = chain.find((n) => n.depth === 0);
  if (self) {
    for (const name of Object.keys(self.attrs)) {
      if (name.startsWith("phx-") && EVENT_BINDINGS.has(name.slice(4))) add(self, name, "on the element");
    }
  }
  const clicker = chain.find((n) => n.depth > 0 && "phx-click" in n.attrs);
  if (clicker && !(self && "phx-click" in self.attrs)) add(clicker, "phx-click", `on an enclosing <${clicker.tag}>`);
  if (facts && facts.form) {
    for (const name of ["phx-change", "phx-submit"]) {
      if (name in facts.form.attrs) add(facts.form, name, "on the enclosing form");
    }
  }
  return found;
}

/** The phx-hook names on the element and its ancestors, closest first. */
export function hooksInChain(facts) {
  const chain = Array.isArray(facts && facts.chain) ? facts.chain : [];
  return chain.filter((n) => n.attrs["phx-hook"]).map((n) => ({
    name: n.attrs["phx-hook"], depth: n.depth, id: n.attrs.id ?? null,
  }));
}
