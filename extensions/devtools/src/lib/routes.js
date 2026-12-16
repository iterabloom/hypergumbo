// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Matching the inspected page's URL path against the map's routes.
//
// Phoenix route patterns are written with ":name" segments and an optional
// trailing "*glob". A path can fit several patterns ("/profile/settings"
// fits both "/profile/settings" and "/:profile_username/..."-style
// patterns), and Phoenix itself takes the first route declared. The map
// keeps routes in declaration order only within one file, and scopes can
// reorder things, so the match here prefers the most specific pattern: the
// one with the most literal segments, then the fewest parameters. When two
// patterns tie and name different LiveViews, both are returned, so the pane
// shows a choice instead of picking one.

function segments(path) {
  return String(path || "").split("/").filter((s) => s.length > 0);
}

/**
 * How well one pattern fits a path, or null if it does not.
 * @returns {{literal: number, params: number, glob: boolean} | null}
 */
export function fit(pattern, path) {
  const pat = segments(pattern);
  const got = segments(path).map((s) => {
    try { return decodeURIComponent(s); } catch { return s; }
  });
  let literal = 0;
  let params = 0;
  for (let i = 0; i < pat.length; i++) {
    const p = pat[i];
    if (p.startsWith("*")) {
      return { literal, params, glob: true };
    }
    if (i >= got.length) return null;
    if (p.startsWith(":")) {
      params++;
    } else if (p === got[i]) {
      literal++;
    } else {
      return null;
    }
  }
  if (got.length !== pat.length) return null;
  return { literal, params, glob: false };
}

/**
 * The routes that fit a path best.
 * @param {string} path  location.pathname of the inspected page
 * @param {object[]} routes  the map's routes
 * @returns {{best: object[], liveViews: string[]}}
 */
export function matchRoute(path, routes) {
  const scored = [];
  for (const route of Array.isArray(routes) ? routes : []) {
    if (!route || typeof route.pattern !== "string") continue;
    const f = fit(route.pattern, path);
    if (f) scored.push({ route, f });
  }
  if (!scored.length) return { best: [], liveViews: [] };
  const rank = (x) => [x.f.glob ? 0 : 1, x.f.literal, -x.f.params];
  scored.sort((a, b) => {
    const ra = rank(a);
    const rb = rank(b);
    for (let i = 0; i < ra.length; i++) if (ra[i] !== rb[i]) return rb[i] - ra[i];
    return 0;
  });
  const top = rank(scored[0]).join(",");
  const best = scored.filter((x) => rank(x).join(",") === top).map((x) => x.route);
  const liveViews = [...new Set(best.map((r) => r.live_view).filter(Boolean))];
  return { best, liveViews };
}
