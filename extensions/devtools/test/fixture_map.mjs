// SPDX-License-Identifier: AGPL-3.0-or-later
//
// A small hand-made ui_map.json for the tests: the shapes `hypergumbo
// ui-map` writes (schema hypergumbo.ui_map/1), for an imaginary Phoenix app
// with one LiveView per kind of case the lookup has to tell apart:
//   - SongLive (route /songs/:id) with play_pause (three branches, the
//     first two broadcasting Pause / Play to receivers that push "pause" /
//     "play"), delete (irreversible effects), and a validate it shares a
//     name with the form component;
//   - FormComponent (a live_component, @myself) with two validate clauses
//     told apart by _target, and a save;
//   - PlayerLive, rendered with live_render id "player", with switch;
//   - Nav, a lifecycle hook (attach_hook) that takes "ping" on every page;
//   - two modules with a "refresh" handler, for "one of N".
// Built fresh by each call, so a test can change it without affecting others.

export function fixtureMap() {
  const handlers = {
    "h:SongLive:play_pause:20": {
      module: "AppWeb.SongLive", module_kind: "live_view", event: "play_pause",
      file: "lib/app_web/live/song_live.ex", line: 20, end_line: 32,
      clause: "lib/app_web/live/song_live.ex:20-32", lifecycle_hook: false, private: false,
      params_pattern: "_", param_keys: [], param_literals: {}, guard: null,
      branches: [
        { head: "playing and can_control?", lines: [23, 25] },
        { head: "can_control?", lines: [26, 28] },
        { head: "true", lines: [29, 30] },
      ],
      calls: [
        { function: "App.Media.pause_song", at: "lib/app/media.ex:10", called_at: "lib/app_web/live/song_live.ex:24", branch: 0,
          calls: [{ function: "App.Media.broadcast!", at: "lib/app/media.ex:50", called_at: "lib/app/media.ex:12", branch: null,
            calls: [{ function: "App.Media.topic", at: "lib/app/media.ex:60", called_at: "lib/app/media.ex:51", branch: null, folded: true, fold_reason: "depth" }],
            effects: [{ kind: "broadcast", call: "PubSub.broadcast!", at: "lib/app/media.ex:51", via: [], branch: null, irreversible: true, message_tags: [] }] }],
          effects: [
            { kind: "db_write", call: "Repo.update", at: "lib/app/media.ex:11", via: [], branch: null, irreversible: true },
            { kind: "broadcast", call: "PubSub.broadcast!", at: "lib/app/media.ex:51", via: [], branch: null, irreversible: true, message_tags: [] },
          ] },
        { function: "App.Media.play_song", at: "lib/app/media.ex:20", called_at: "lib/app_web/live/song_live.ex:27", branch: 1,
          calls: [], effects: [{ kind: "broadcast", call: "PubSub.broadcast!", at: "lib/app/media.ex:22", via: [], branch: null, irreversible: true, message_tags: ["Play"] }] },
      ],
      effects: [
        { kind: "db_write", call: "Repo.update", at: "lib/app/media.ex:11", via: ["pause_song"], branch: 0, irreversible: true },
        { kind: "broadcast", call: "PubSub.broadcast!", at: "lib/app/media.ex:51", via: ["pause_song", "broadcast!"], branch: 0, irreversible: true, message_tags: ["Pause"],
          receivers: [
            { module: "AppWeb.PlayerLive", module_kind: "live_view", at: "lib/app_web/live/player_live.ex:40", how_found: "handle_info head matches Pause", pushes: ["pause"] },
            { module: "AppWeb.SongLive", module_kind: "live_view", at: "lib/app_web/live/song_live.ex:60", how_found: "handle_info head matches Pause", pushes: [] },
          ] },
        { kind: "broadcast", call: "PubSub.broadcast!", at: "lib/app/media.ex:22", via: ["play_song"], branch: 1, irreversible: true, message_tags: ["Play"],
          receivers: [{ module: "AppWeb.PlayerLive", module_kind: "live_view", at: "lib/app_web/live/player_live.ex:44", how_found: "handle_info head matches Play", pushes: ["play"] }] },
      ],
      replies: [],
      how_found: ['def handle_event("play_pause", ...) at lib/app_web/live/song_live.ex:20'],
    },
    "h:SongLive:delete:35": {
      module: "AppWeb.SongLive", module_kind: "live_view", event: "delete",
      file: "lib/app_web/live/song_live.ex", line: 35, end_line: 40,
      clause: "lib/app_web/live/song_live.ex:35-40", lifecycle_hook: false, private: false,
      params_pattern: '%{"id" => id}', param_keys: ["id"], param_literals: {}, guard: null,
      branches: [],
      calls: [],
      effects: [
        { kind: "db_delete", call: "Repo.delete", at: "lib/app_web/live/song_live.ex:36", via: [], branch: null, irreversible: true },
        { kind: "file_delete", call: "File.rm!", at: "lib/app_web/live/song_live.ex:37", via: [], branch: null, irreversible: true },
        { kind: "flash", call: "put_flash", at: "lib/app_web/live/song_live.ex:38", via: [], branch: null, irreversible: false },
        { kind: "push_to_browser", call: "push_event", at: "lib/app_web/live/song_live.ex:39", via: [], branch: null, irreversible: false, event: "removed" },
      ],
      replies: [{ push_event: "removed", at: "lib/app_web/live/song_live.ex:39", via: [], branch: null, js_receivers: ["assets/js/app.js:12"] }],
      how_found: [],
    },
    "h:SongLive:validate:42": {
      module: "AppWeb.SongLive", module_kind: "live_view", event: "validate",
      file: "lib/app_web/live/song_live.ex", line: 42, end_line: 43,
      clause: "lib/app_web/live/song_live.ex:42-43", lifecycle_hook: false, private: false,
      params_pattern: '%{"song" => p}', param_keys: ["song"], param_literals: {}, guard: null,
      branches: [], calls: [], effects: [], replies: [], how_found: [],
    },
    "h:FormComponent:validate:10": {
      module: "AppWeb.FormComponent", module_kind: "live_component", event: "validate",
      file: "lib/app_web/live/form_component.ex", line: 10, end_line: 12,
      clause: "lib/app_web/live/form_component.ex:10-12", lifecycle_hook: false, private: false,
      params_pattern: '%{"_target" => ["mp3"]}', param_keys: ["_target"], param_literals: { _target: ["mp3"] }, guard: null,
      branches: [], calls: [], effects: [], replies: [], how_found: [],
    },
    "h:FormComponent:validate:14": {
      module: "AppWeb.FormComponent", module_kind: "live_component", event: "validate",
      file: "lib/app_web/live/form_component.ex", line: 14, end_line: 15,
      clause: "lib/app_web/live/form_component.ex:14-15", lifecycle_hook: false, private: false,
      params_pattern: '%{"songs" => params, "_target" => ["songs", _, _]}', param_keys: ["_target", "songs"], param_literals: {}, guard: null,
      branches: [], calls: [], effects: [], replies: [], how_found: [],
    },
    "h:FormComponent:save:20": {
      module: "AppWeb.FormComponent", module_kind: "live_component", event: "save",
      file: "lib/app_web/live/form_component.ex", line: 20, end_line: 22,
      clause: "lib/app_web/live/form_component.ex:20-22", lifecycle_hook: false, private: false,
      params_pattern: '%{"songs" => params}', param_keys: ["songs"], param_literals: {}, guard: "map_size(params) > 0",
      branches: [], calls: [],
      effects: [{ kind: "db_transaction", call: "Repo.transaction", at: "lib/app_web/live/form_component.ex:21", via: [], branch: null, irreversible: true }],
      replies: [], how_found: [],
    },
    "h:FormComponent:save:24": {
      module: "AppWeb.FormComponent", module_kind: "live_component", event: "save",
      file: "lib/app_web/live/form_component.ex", line: 24, end_line: 25,
      clause: "lib/app_web/live/form_component.ex:24-25", lifecycle_hook: false, private: false,
      params_pattern: "%{} = _params", param_keys: [], param_literals: {}, guard: null,
      branches: [], calls: [], effects: [], replies: [], how_found: [],
    },
    "h:PlayerLive:switch:30": {
      module: "AppWeb.PlayerLive", module_kind: "live_view", event: "switch",
      file: "lib/app_web/live/player_live.ex", line: 30, end_line: 31,
      clause: "lib/app_web/live/player_live.ex:30-31", lifecycle_hook: false, private: false,
      params_pattern: '%{"user_id" => id}', param_keys: ["user_id"], param_literals: {}, guard: null,
      branches: [], calls: [], effects: [{ kind: "db_read", call: "Repo.get", at: "lib/app_web/live/player_live.ex:31", via: [], branch: null, irreversible: false }],
      replies: [], how_found: [],
    },
    "h:Nav:ping:8": {
      module: "AppWeb.Nav", module_kind: "component", event: "ping",
      file: "lib/app_web/live/nav.ex", line: 8, end_line: 10,
      clause: "lib/app_web/live/nav.ex:8-10", lifecycle_hook: true, private: true,
      params_pattern: '%{"rtt" => rtt}', param_keys: ["rtt"], param_literals: {}, guard: null,
      branches: [], calls: [],
      effects: [{ kind: "push_to_browser", call: "push_event", at: "lib/app_web/live/nav.ex:10", via: [], branch: null, irreversible: false, event: "pong" }],
      replies: [{ push_event: "pong", at: "lib/app_web/live/nav.ex:10", via: [], branch: null, js_receivers: [] }],
      how_found: [],
    },
    "h:SongLive:refresh:50": {
      module: "AppWeb.SongLive", module_kind: "live_view", event: "refresh",
      file: "lib/app_web/live/song_live.ex", line: 50, end_line: 50,
      clause: "lib/app_web/live/song_live.ex:50-50", lifecycle_hook: false, private: false,
      params_pattern: "_", param_keys: [], param_literals: {}, guard: null,
      branches: [], calls: [], effects: [], replies: [], how_found: [],
    },
    "h:PlayerLive:refresh:50": {
      module: "AppWeb.PlayerLive", module_kind: "live_view", event: "refresh",
      file: "lib/app_web/live/player_live.ex", line: 50, end_line: 50,
      clause: "lib/app_web/live/player_live.ex:50-50", lifecycle_hook: false, private: false,
      params_pattern: "_", param_keys: [], param_literals: {}, guard: null,
      branches: [], calls: [], effects: [], replies: [], how_found: [],
    },
  };
  const trig = (id, o) => Object.assign({ id, tag: "button", target: null, dom_id: null, how_found: [], confidence: "high", pushes: [] }, o);
  const triggers = [
    trig("t001", { kind: "server_event", event: "play_pause", attribute: "phx-click", owner: "AppWeb.SongLive", file: "lib/app_web/live/song_live.html.heex", line: 5, handlers: ["h:SongLive:play_pause:20"] }),
    trig("t002", { kind: "server_event", event: "delete", attribute: "phx-click", owner: "AppWeb.SongLive", file: "lib/app_web/live/song_live.html.heex", line: 9, handlers: ["h:SongLive:delete:35"], dom_id: "songs" }),
    trig("t003", { kind: "server_event", event: "validate", attribute: "phx-change", owner: "AppWeb.FormComponent", target: "@myself", file: "lib/app_web/live/form_component.ex", line: 40, handlers: ["h:FormComponent:validate:10", "h:FormComponent:validate:14"], dom_id: "song-form" }),
    trig("t004", { kind: "server_event", event: "save", attribute: "phx-submit", owner: "AppWeb.FormComponent", target: "@myself", file: "lib/app_web/live/form_component.ex", line: 40, handlers: ["h:FormComponent:save:20", "h:FormComponent:save:24"], dom_id: "song-form" }),
    trig("t005", { kind: "server_event", event: "switch", attribute: "phx-click", owner: "AppWeb.SongLive", target: "#player", file: "lib/app_web/live/song_live.html.heex", line: 12, handlers: ["h:PlayerLive:switch:30"] }),
    trig("t006", { kind: "server_event", event: "ping", attribute: "hook:Ping", owner: "AppWeb.Layouts", file: "lib/app_web/components/layouts.ex", line: 3, handlers: ["h:Nav:ping:8"], confidence: "medium" }),
    trig("t007", { kind: "builtin", event: "lv:clear-flash", attribute: "phx-click", owner: "AppWeb.CoreComponents", file: "lib/app_web/components/core_components.ex", line: 20, handlers: [] }),
    trig("t008", { kind: "server_event", event: "validate", attribute: "phx-change", owner: "AppWeb.SongLive", file: "lib/app_web/live/song_live.html.heex", line: 20, handlers: ["h:SongLive:validate:42"] }),
  ];
  const byEvent = {};
  const byModuleEvent = {};
  for (const [id, h] of Object.entries(handlers)) {
    (byEvent[h.event] = byEvent[h.event] || []).push(id);
    (byModuleEvent[`${h.module}|${h.event}`] = byModuleEvent[`${h.module}|${h.event}`] || []).push(id);
  }
  const byTriggerEvent = {};
  for (const t of triggers) if (t.event) (byTriggerEvent[t.event] = byTriggerEvent[t.event] || []).push(t.id);
  return {
    schema: "hypergumbo.ui_map/1",
    repo: "app",
    commit: "0123456789abcdef0123456789abcdef01234567",
    dirty: false,
    inputs: 9,
    frameworks: ["phoenix_live_view"],
    routes: [
      { pattern: "/songs/:id", live_view: "AppWeb.SongLive", action: "show", at: "lib/app_web/router.ex:10" },
      { pattern: "/songs/new", live_view: "AppWeb.FormLive", action: "new", at: "lib/app_web/router.ex:9" },
      { pattern: "/a/:x", live_view: "AppWeb.ALive", action: null, at: "lib/app_web/router.ex:11" },
      { pattern: "/:x/b", live_view: "AppWeb.BLive", action: null, at: "lib/app_web/router.ex:12" },
      { pattern: "/files/*path", live_view: "AppWeb.FilesLive", action: null, at: "lib/app_web/router.ex:13" },
    ],
    modules: {
      "AppWeb.SongLive": { kind: "live_view", at: "lib/app_web/live/song_live.ex:1", lifecycle_hook: false },
      "AppWeb.FormComponent": { kind: "live_component", at: "lib/app_web/live/form_component.ex:1", lifecycle_hook: false },
      "AppWeb.PlayerLive": { kind: "live_view", at: "lib/app_web/live/player_live.ex:1", lifecycle_hook: false },
      "AppWeb.Nav": { kind: "component", at: "lib/app_web/live/nav.ex:1", lifecycle_hook: true },
    },
    triggers,
    trigger_counts: { builtin: 1, server_event: 7 },
    handlers,
    hooks: {
      Ping: { defined_at: "assets/js/app.js:30", receives: ["pong"], sends: ["ping"], triggers: ["t006"], used_by: ["AppWeb.Layouts"] },
      Audio: { defined_at: "assets/js/app.js:40", receives: ["play", "pause"], sends: [], triggers: [], used_by: ["AppWeb.PlayerLive"] },
    },
    lookup: {
      by_event: byEvent,
      by_module_event: byModuleEvent,
      by_route_event: byModuleEvent,
      by_trigger_event: byTriggerEvent,
      by_hook: { Ping: ["t006"], Audio: [] },
      by_dom_id: { player: "AppWeb.PlayerLive", songs: "AppWeb.SongLive", "song-form": "AppWeb.FormComponent" },
    },
    checks: {
      unhandled_events: [{ trigger: "t099", event: "ghost", at: "lib/x.heex:1", reason: "no handle_event" }],
      untriggered_handlers: [{ handler: "h:SongLive:refresh:50", event: "refresh", at: "lib/app_web/live/song_live.ex:50-50" }],
      unrendered_components: [{ module: "AppWeb.OldComponent", at: "lib/app_web/live/old.ex:1" }],
    },
    unresolved: [],
  };
}

/** Element facts as FACTS_EXPRESSION returns them. */
export function facts({ attrs = {}, tag = "button", path = "/songs/7", host = "localhost:4000", root = { id: "phx-F123", main: true },
  ancestors = [], form = null, component = null } = {}) {
  return {
    url: { protocol: "http:", host, path },
    chain: [{ depth: 0, tag, attrs }, ...ancestors.map((a, i) => Object.assign({ depth: i + 1 }, a))],
    root,
    component,
    form,
    dev_location: null,
    liveview_version: "1.0.0",
  };
}
