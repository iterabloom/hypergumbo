// SPDX-License-Identifier: AGPL-3.0-or-later
//
// From what the selected element shows to the handler clauses in the map.
//
// Every key used here is something a production page exposes: event names,
// phx-target values, element ids, hook names and the URL path (the map's
// rule in the design, §4). Template file and line are only shown, never
// matched on, except that a dev build's source annotation may confirm a
// trigger site.
//
// The order for one pushed event, from strongest to weakest:
//   1. phx-target="#id"   the module whose template has that id;
//   2. phx-target=<cid>   a component that targets itself (@myself) with
//                         that event, narrowed by the ids around the element;
//   3. no target          the LiveView the element sits in: its root's id,
//                         else the route the URL matches;
//   4. the event name alone: "the only handler" or "one of N".
// A module's own clauses come first; a handler attached to every LiveView
// with attach_hook is shown as "also sees", or as the handler when the
// module has none. Confidence never rises above what the map states for
// the trigger, and the reason is always given in words.

import { matchRoute } from "./routes.js";
import { effectiveBindings, hooksInChain, parseBinding } from "./element_facts.js";

export const CONFIDENCE = ["none", "low", "medium", "high"];

function weaker(a, b) {
  return CONFIDENCE.indexOf(a) <= CONFIDENCE.indexOf(b) ? a : b;
}

function get(table, key) {
  if (!table || typeof table !== "object" || typeof key !== "string") return undefined;
  return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : undefined;
}

function short(module) {
  return String(module || "").split(".").pop();
}

/** Plain-JSON-safe copy of the lookup tables, with empty defaults. */
function tables(map) {
  const lk = (map && map.lookup) || {};
  return {
    byEvent: lk.by_event || {},
    byModuleEvent: lk.by_module_event || lk.by_route_event || {},
    byTriggerEvent: lk.by_trigger_event || {},
    byHook: lk.by_hook || {},
    byDomId: lk.by_dom_id || {},
  };
}

/** The ids on the element and its ancestors, closest first. */
function chainIds(facts) {
  const chain = Array.isArray(facts && facts.chain) ? facts.chain : [];
  return chain.map((n) => n.attrs && n.attrs.id).filter((x) => typeof x === "string" && x);
}

/**
 * Which LiveView module the element sits in.
 * @returns {{module: string|null, how: string, route: object|null, choices: string[]}}
 */
export function rootModule(map, facts) {
  const t = tables(map);
  const path = facts && facts.url ? facts.url.path : "";
  const routed = matchRoute(path, map && map.routes);
  const route = routed.best.length === 1 ? routed.best[0] : null;
  const rootId = facts && facts.root ? facts.root.id : null;
  const byId = get(t.byDomId, rootId);
  if (byId) {
    return { module: byId, how: `the LiveView root around it has id "${rootId}", which ${short(byId)} renders`, route, choices: [] };
  }
  if (routed.liveViews.length === 1 && (!facts.root || facts.root.main !== false)) {
    const r = routed.best[0];
    return { module: routed.liveViews[0], how: `the URL path matches the route ${r.pattern} (${r.at})`, route: r, choices: [] };
  }
  if (routed.liveViews.length > 1) {
    return { module: null, how: `the URL path matches ${routed.liveViews.length} routes`, route: null, choices: routed.liveViews };
  }
  return { module: null, how: "neither the URL path nor the LiveView root's id is in the map", route: null, choices: [] };
}

function lifecycleHandlers(map, event, t) {
  const ids = get(t.byEvent, event) || [];
  return ids.filter((id) => {
    const h = get(map.handlers, id);
    return h && h.lifecycle_hook;
  });
}

/** The trigger sites in the map that this binding most likely is. */
function sitesFor(map, event, attribute, modules, ids) {
  const t = tables(map);
  const triggerIds = get(t.byTriggerEvent, event) || [];
  const byId = new Map((map.triggers || []).map((tr) => [tr.id, tr]));
  const all = triggerIds.map((id) => byId.get(id)).filter(Boolean);
  const scored = all.map((tr) => {
    let score = 0;
    if (tr.dom_id && ids.includes(tr.dom_id)) score += 4;
    if (modules.includes(tr.owner)) score += 2;
    if (tr.attribute === attribute) score += 1;
    return { tr, score };
  });
  scored.sort((a, b) => b.score - a.score);
  const top = scored.length ? scored[0].score : 0;
  return scored.filter((x) => x.score === top).slice(0, 5).map(({ tr }) => ({
    trigger: tr.id, file: tr.file, line: tr.line, owner: tr.owner, confidence: tr.confidence,
  }));
}

/**
 * Resolve one pushed event to handler clauses.
 * @returns {{confidence: string, how: string[], handlers: string[], alsoSees: string[],
 *            module: string|null, kind: string}}
 */
export function resolvePush(map, facts, push, root) {
  const t = tables(map);
  const event = push.event;
  const target = push.target == null ? null : String(push.target).trim();
  const how = [];
  const out = { kind: "server_event", confidence: "none", how, handlers: [], alsoSees: [], module: null };
  if (event.startsWith("lv:")) {
    out.kind = "builtin";
    out.confidence = "high";
    how.push(`"${event}" is LiveView's own event; LiveView answers it itself`);
    return out;
  }
  const ids = chainIds(facts);
  const take = (module, confidence, reason) => {
    const own = get(t.byModuleEvent, `${module}|${event}`) || [];
    const hooks = lifecycleHandlers(map, event, t).filter((id) => !own.includes(id));
    if (own.length) {
      out.handlers = own;
      out.alsoSees = hooks;
      out.module = module;
      out.confidence = confidence;
      how.push(reason);
      return true;
    }
    if (hooks.length) {
      out.handlers = hooks;
      out.module = module;
      out.confidence = weaker(confidence, "medium");
      how.push(reason, `${short(module)} has no handle_event for "${event}"; a hook attached with attach_hook takes it`);
      return true;
    }
    how.push(`${reason}, but ${short(module)} has no handle_event for "${event}"`);
    return false;
  };

  if (target && target.startsWith("#")) {
    const id = target.slice(1);
    const module = get(t.byDomId, id);
    if (module && take(module, "high", `phx-target "${target}" is an element in ${short(module)}'s template`)) return out;
    if (!module) how.push(`phx-target "${target}" is not an id the map knows`);
  } else if (target && /^\d+$/.test(target)) {
    const triggers = (get(t.byTriggerEvent, event) || [])
      .map((id) => (map.triggers || []).find((tr) => tr.id === id))
      .filter((tr) => tr && tr.target === "@myself");
    const idOwners = ids.map((id) => get(t.byDomId, id)).filter(Boolean);
    let owners = [...new Set(triggers.map((tr) => tr.owner))];
    const near = owners.filter((o) => idOwners.includes(o));
    if (near.length) owners = near;
    const handlers = [...new Set(triggers.filter((tr) => owners.includes(tr.owner)).flatMap((tr) => tr.handlers || []))];
    if (owners.length === 1 && handlers.length) {
      out.handlers = handlers;
      out.module = owners[0];
      out.confidence = "high";
      how.push(`phx-target is component ${target} (the page's number for it); ${short(owners[0])} is the component that sends "${event}" to itself`
        + (near.length ? " and renders the ids around this element" : ""));
      return out;
    }
    if (owners.length > 1 && handlers.length) {
      out.handlers = handlers;
      out.confidence = "low";
      how.push(`phx-target is component ${target}; ${owners.length} components send "${event}" to themselves: ${owners.map(short).join(", ")}`);
      return out;
    }
    how.push(`phx-target is component ${target}, and no component in the map sends "${event}" to itself`);
  } else if (target) {
    how.push(`phx-target "${target}" is a selector the map can't follow`);
  } else if (root.module) {
    if (take(root.module, "high", `it has no phx-target, so it goes to the LiveView it sits in, ${short(root.module)} (${root.how})`)) return out;
  } else {
    how.push(`it has no phx-target; ${root.how}`);
  }

  const candidates = get(t.byEvent, event) || [];
  out.handlers = candidates;
  if (candidates.length === 1) {
    const h = get(map.handlers, candidates[0]);
    out.module = h ? h.module : null;
    out.confidence = "medium";
    how.push(`${short(out.module)} has the only handle_event for "${event}" in the code`);
  } else if (candidates.length > 1) {
    out.confidence = "low";
    how.push(`one of ${candidates.length} handlers for "${event}"`);
  } else {
    out.kind = "unhandled";
    out.confidence = "none";
    how.push(`no handle_event for "${event}" in your local code: if the page sends it, the LiveView process crashes, or production runs different code`);
  }
  return out;
}

/**
 * Everything the pane shows about one selected element.
 * @param {object} map  a loaded ui_map.json
 * @param {object} facts  the result of FACTS_EXPRESSION
 */
export function explain(map, facts) {
  const t = tables(map);
  const root = rootModule(map, facts);
  const ids = chainIds(facts);
  const items = [];
  for (const b of effectiveBindings(facts)) {
    const binding = { attribute: b.attribute, how: b.how, tag: b.tag, id: b.id, depth: b.depth };
    const parsed = parseBinding(b.value);
    if (parsed.unreadable) {
      items.push({ kind: "unreadable", binding });
      continue;
    }
    for (const p of parsed.pushes) {
      const target = p.target != null ? p.target : b.target;
      const resolution = resolvePush(map, facts, { event: p.event, target }, root);
      const modules = resolution.module ? [resolution.module] : [];
      if (root.module) modules.push(root.module);
      items.push({
        kind: resolution.kind,
        binding,
        event: p.event,
        target: target == null ? null : String(target),
        resolution,
        sites: sitesFor(map, p.event, b.attribute, modules, ids),
      });
    }
    if (parsed.navigations.length) {
      items.push({ kind: "navigation", binding, commands: parsed.navigations });
    }
    if (parsed.clientOnly.length && !parsed.pushes.length) {
      items.push({ kind: "client_only", binding, commands: parsed.clientOnly });
    }
  }
  const hooks = hooksInChain(facts).map((h) => {
    const info = get(map.hooks, h.name);
    const triggerIds = get(t.byHook, h.name) || [];
    const handlers = [...new Set(triggerIds
      .map((id) => (map.triggers || []).find((tr) => tr.id === id))
      .filter(Boolean)
      .flatMap((tr) => tr.handlers || []))];
    return { name: h.name, depth: h.depth, known: Boolean(info), info: info || null, handlers };
  });
  const drift = [];
  for (const h of hooks) {
    if (!h.known) drift.push(`This page uses the hook "${h.name}", which your local code doesn't define: production may be running different code.`);
  }
  for (const it of items) {
    if (it.kind === "unhandled") drift.push(`This page sends "${it.event}", which no handle_event in your local code takes.`);
  }
  if (facts && facts.url && !matchRoute(facts.url.path, map.routes).best.length && (map.routes || []).length) {
    drift.push(`The URL path matches no live route in your local code.`);
  }
  return {
    page: {
      host: facts && facts.url ? facts.url.host : null,
      path: facts && facts.url ? facts.url.path : null,
      route: root.route,
      routeChoices: root.choices,
      rootModule: root.module,
      rootHow: root.how,
      devLocation: facts ? facts.dev_location || null : null,
    },
    items,
    hooks,
    drift,
  };
}

/** Collect every handler id an explanation refers to, in order, once. */
export function handlerIds(explanation) {
  const seen = [];
  const add = (id) => { if (!seen.includes(id)) seen.push(id); };
  for (const it of explanation.items) {
    if (it.resolution) {
      it.resolution.handlers.forEach(add);
      it.resolution.alsoSees.forEach(add);
    }
  }
  for (const h of explanation.hooks) h.handlers.forEach(add);
  return seen;
}
