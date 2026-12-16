// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Plain-language text for what a handler does, from fixed templates.
//
// The design (§7) asks that the plain line comes first and the technical
// name second, and that both come from typed effects through fixed
// templates, never improvised, so the text can never claim more than the
// analysis found. Every sentence here is built from a template keyed by the
// map's effect kind; an effect kind the extension doesn't know is shown by
// its technical name only.
//
// The map's call tree repeats each effect at every level above the call
// that causes it (a node's "effects" include its descendants'), so
// directEffects() keeps only the effects a node causes itself. That is what
// lets the pane group each effect under the function that causes it.

export const EFFECT_TEXT = {
  db_read: "reads from the database",
  db_write: "saves changes to the database",
  db_delete: "deletes a database record",
  db_transaction: "saves changes to the database as one all-or-nothing step",
  file_read: "reads a file on the server",
  file_write: "writes a file on the server",
  file_delete: "deletes a file on the server",
  external_program: "runs a separate program on the server",
  external_http: "calls another web service",
  broadcast: "tells other open pages that something happened",
  push_to_browser: "tells your browser to run something",
  navigation: "sends your browser to another page",
  flash: "shows a short message on the page",
  process_message: "sends a message to another part of the server",
};

export const GLOSSARY = {
  LiveView: "A page whose code runs on the server. The browser keeps a live connection open, sends it your clicks, and gets back changes to the page.",
  LiveComponent: "A piece of a LiveView page with its own code and state. Events can be sent to it with phx-target.",
  handle_event: "The server function that receives an event from the browser, such as a click or a form change.",
  handle_info: "The server function that receives a message from elsewhere on the server, such as a broadcast.",
  handle_params: "The server function that runs when the page's URL changes without a full reload.",
  PubSub: "The server's way of telling every page that listens on a topic that something happened. Other people's open pages can update because of it.",
  Ecto: "The library the app uses to talk to the database. Repo is its main module.",
  socket: "The server's record of one open page: what it shows and who is looking at it.",
  hook: "A piece of browser JavaScript attached to an element with phx-hook. It can send events to the server and receive events pushed back.",
  "phx-target": "Where an event goes: to a component (a number on the page, @myself in the code), or to the module that renders the element with that id.",
  "lib/app_web": "In a Phoenix app, the folder ending in _web is the web layer (pages, components, routes); the other folder under lib is the business logic and database code.",
  attach_hook: "Code that adds a handler to every LiveView that uses it, often for things like presence or pings.",
};

export const IRREVERSIBLE = new Set([
  "db_write", "db_delete", "db_transaction", "file_write", "file_delete", "external_program", "broadcast",
]);

function short(module) {
  return String(module || "").split(".").pop();
}

function basename(at) {
  const s = String(at || "");
  const slash = s.lastIndexOf("/");
  return slash >= 0 ? s.slice(slash + 1) : s;
}

function effectKey(e) {
  return `${e.kind}|${e.at}|${e.call}`;
}

/** The one-line plain text for an effect, and its technical name. */
export function effectLine(effect) {
  const kind = effect && effect.kind;
  let plain = Object.prototype.hasOwnProperty.call(EFFECT_TEXT, kind) ? EFFECT_TEXT[kind] : null;
  if (kind === "push_to_browser" && effect.event) plain = `tells your browser to run "${effect.event}"`;
  if (kind === "broadcast" && Array.isArray(effect.message_tags) && effect.message_tags.length) {
    plain = `tells other open pages that something happened (${effect.message_tags.join(", ")})`;
  }
  return {
    plain: plain || effect.call || String(kind),
    technical: effect.call || String(kind),
    at: effect.at || null,
    kind: String(kind),
    irreversible: IRREVERSIBLE.has(kind),
  };
}

function childKeys(node) {
  const keys = new Set();
  for (const c of Array.isArray(node.calls) ? node.calls : []) {
    for (const e of Array.isArray(c.effects) ? c.effects : []) keys.add(effectKey(e));
  }
  return keys;
}

/** The effects a call-tree node causes itself, not through the calls under it. */
export function directEffects(node) {
  const below = childKeys(node);
  return (Array.isArray(node.effects) ? node.effects : []).filter((e) => !below.has(effectKey(e)));
}

/** The call tree with each effect under the function that causes it. */
export function effectTree(node, depth = 0) {
  return (Array.isArray(node.calls) ? node.calls : []).map((c) => ({
    function: c.function,
    at: c.at || null,
    calledAt: c.called_at || null,
    branch: c.branch == null ? null : c.branch,
    folded: Boolean(c.folded),
    foldReason: c.fold_reason || null,
    effects: directEffects(c).map(effectLine),
    children: c.folded || depth > 8 ? [] : effectTree(c, depth + 1),
  }));
}

/** Every broadcast receiver in a handler's effects: other people's pages. */
export function receivers(handler) {
  const out = [];
  const seen = new Set();
  for (const e of Array.isArray(handler.effects) ? handler.effects : []) {
    if (e.kind !== "broadcast") continue;
    for (const r of Array.isArray(e.receivers) ? e.receivers : []) {
      const key = `${r.module}|${r.at}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push({ module: r.module, at: r.at, how: r.how_found || null, tags: e.message_tags || [] });
    }
  }
  return out;
}

/** What the browser may get back: pushed events and where its JS takes them. */
export function replies(handler) {
  return (Array.isArray(handler.replies) ? handler.replies : []).map((r) => ({
    event: r.push_event,
    at: r.at || null,
    branch: r.branch == null ? null : r.branch,
    jsReceivers: Array.isArray(r.js_receivers) ? r.js_receivers : [],
  }));
}

/**
 * The plain summary of one handler clause.
 * @param {string} id  the handler id
 * @param {object} handler  map.handlers[id]
 */
export function summarize(id, handler) {
  const effects = (Array.isArray(handler.effects) ? handler.effects : []).map(effectLine);
  const kinds = [];
  for (const e of effects) if (!kinds.includes(e.plain)) kinds.push(e.plain);
  const others = receivers(handler);
  const branches = Array.isArray(handler.branches) ? handler.branches : [];
  const where = handler.clause || `${handler.file}:${handler.line}`;
  const sentences = [];
  sentences.push(`The server runs handle_event("${handler.event}") in ${short(handler.module)}, at ${basename(where)}.`);
  if (kinds.length) {
    sentences.push(`It ${listJoin(kinds)}.`);
  } else {
    sentences.push("The map found no database, file, program or broadcast effects under it.");
  }
  if (branches.length > 1) {
    sentences.push(`It can take ${branches.length} different paths, so not all of this runs on one click.`);
  } else if (branches.length === 1) {
    sentences.push("Part of this runs only when a condition holds, so not all of it runs on every click.");
  }
  if (others.length) {
    sentences.push(`Other people's open pages may change: ${listJoin([...new Set(others.map((r) => short(r.module)))])} receive it.`);
  }
  return {
    id,
    module: handler.module,
    event: handler.event,
    where,
    sentences,
    effects,
    tree: effectTree(handler),
    own: directEffects(handler).map(effectLine),
    others,
    replies: replies(handler),
    branches: branches.map((b, i) => ({ index: i, head: b.head, lines: b.lines })),
    paramsPattern: handler.params_pattern || null,
    lifecycleHook: Boolean(handler.lifecycle_hook),
    irreversible: effects.some((e) => e.irreversible),
  };
}

export function listJoin(items) {
  if (items.length <= 1) return items.join("");
  if (items.length === 2) return `${items[0]} and ${items[1]}`;
  return `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`;
}

/** The plain line for a confidence level. */
export function confidenceText(level) {
  return {
    high: "The code says this directly.",
    medium: "Likely, but worked out indirectly.",
    low: "One of several possibilities.",
    none: "No handler found.",
  }[level] || "Unknown confidence.";
}
