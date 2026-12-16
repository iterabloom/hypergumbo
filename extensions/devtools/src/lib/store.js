// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Where the extension keeps the maps and the per-site settings.
//
// Neither Chrome's service worker nor Firefox's event page stays loaded, so
// nothing the extension needs is held only in memory (design §3.3): maps and
// settings live in storage.local and are read when needed. Every value is
// plain JSON, because Chrome serializes messages and storage as JSON and
// Firefox structured-clones them.
//
// Layout of storage.local:
//   maps:      { "<repo>@<commit12>": <ui_map.json> }
//   mapIndex:  [{ key, repo, commit, dirty, loadedAt, triggers, handlers }]
//   defaultMap: key or null
//   sites:     { "<host>": { map: key|null, production: bool, observe: bool } }
//
// validateMap() is the schema check run on a file before it is stored: the
// file comes from the user's disk, but its text is still untrusted data.

export const SCHEMA = "hypergumbo.ui_map/1";
export const MAX_MAP_BYTES = 8 * 1024 * 1024;

/** Problems with a parsed map, as plain sentences; empty means usable. */
export function validateMap(map) {
  const problems = [];
  if (!map || typeof map !== "object" || Array.isArray(map)) return ["The file is not a JSON object."];
  if (map.schema !== SCHEMA) problems.push(`The file's schema is "${String(map.schema).slice(0, 60)}", not "${SCHEMA}". Make it with: hypergumbo ui-map <repo>.`);
  for (const key of ["triggers", "routes"]) if (!Array.isArray(map[key])) problems.push(`"${key}" is missing or not a list.`);
  for (const key of ["handlers", "lookup", "hooks"]) {
    if (!map[key] || typeof map[key] !== "object" || Array.isArray(map[key])) problems.push(`"${key}" is missing or not an object.`);
  }
  return problems;
}

export function mapKey(map) {
  const commit = map.commit ? String(map.commit).slice(0, 12) : "nocommit";
  return `${String(map.repo || "repo").slice(0, 80)}@${commit}${map.dirty ? "+dirty" : ""}`;
}

export function indexEntry(map, key, now) {
  return {
    key,
    repo: String(map.repo || ""),
    commit: map.commit ? String(map.commit) : null,
    dirty: Boolean(map.dirty),
    loadedAt: now,
    triggers: Array.isArray(map.triggers) ? map.triggers.length : 0,
    handlers: map.handlers ? Object.keys(map.handlers).length : 0,
  };
}

export function siteSettings(sites, host) {
  const s = sites && Object.prototype.hasOwnProperty.call(sites, host) ? sites[host] : null;
  return { map: s && typeof s.map === "string" ? s.map : null, production: Boolean(s && s.production), observe: Boolean(s && s.observe) };
}

/** Thin async wrapper over storage.local, given the api from browser_shim. */
export function makeStore(api) {
  const local = api.storage.local;
  return {
    async all() {
      const got = await local.get(["mapIndex", "defaultMap", "sites"]);
      return { mapIndex: got.mapIndex || [], defaultMap: got.defaultMap || null, sites: got.sites || {} };
    },
    async addMap(map) {
      const key = mapKey(map);
      const { mapIndex, defaultMap } = await this.all();
      const maps = (await local.get("maps")).maps || {};
      maps[key] = map;
      const index = mapIndex.filter((e) => e.key !== key);
      index.push(indexEntry(map, key, new Date().toISOString()));
      await local.set({ maps, mapIndex: index, defaultMap: defaultMap || key });
      return key;
    },
    async removeMap(key) {
      const { mapIndex, defaultMap, sites } = await this.all();
      const maps = (await local.get("maps")).maps || {};
      delete maps[key];
      for (const h of Object.keys(sites)) if (sites[h].map === key) sites[h].map = null;
      const index = mapIndex.filter((e) => e.key !== key);
      await local.set({ maps, mapIndex: index, sites, defaultMap: defaultMap === key ? (index[0] ? index[0].key : null) : defaultMap });
    },
    async setDefault(key) { await local.set({ defaultMap: key }); },
    async setSite(host, patch) {
      const { sites } = await this.all();
      sites[host] = Object.assign(siteSettings(sites, host), patch);
      await local.set({ sites });
    },
    /** The map for a host: its own setting, else the default. */
    async mapFor(host) {
      const { defaultMap, sites } = await this.all();
      const key = siteSettings(sites, host).map || defaultMap;
      if (!key) return { key: null, map: null, settings: siteSettings(sites, host), sites };
      const maps = (await local.get("maps")).maps || {};
      return { key, map: maps[key] || null, settings: siteSettings(sites, host), sites };
    },
  };
}

export function productionHosts(sites) {
  return Object.keys(sites || {}).filter((h) => sites[h] && sites[h].production);
}
