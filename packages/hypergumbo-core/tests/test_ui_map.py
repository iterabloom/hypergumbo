# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for ``hypergumbo ui-map`` (:mod:`hypergumbo_core.ui_map`).

The builder is tested on a small Phoenix LiveView app written into a temp
directory, with a hand-made survey whose call edges sit on the fixture's
real line numbers, so the cascade, effect typing and broadcast receivers can
be checked without running the Elixir analyzer. The readers in
:mod:`.source_text` and :mod:`.effects` are tested on short strings.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.ui_map import SCHEMA, build_ui_map
from hypergumbo_core.ui_map.build import (
    Graph,
    UiMapBuilder,
    _call_text,
    _message_tags,
    blob_sha1,
    source_state,
)
from hypergumbo_core.ui_map.effects import effect_kind, module_from_line, short_call
from hypergumbo_core.ui_map.source_text import (
    SourceText,
    branch_of,
    called_helpers,
    enclosing_tag,
    first_level_branches,
    function_clauses,
    js_navigations,
    js_pushes,
    literal_string,
    literal_value,
    map_literal_entries,
    map_literal_keys,
    matching_close,
    split_top_level,
)

# =============================================================================
# The fixture app
# =============================================================================

ROUTER = '''defmodule AppWeb.Router do
  use AppWeb, :router

  scope "/", AppWeb do
    pipe_through :browser

    live_session :default do
      live "/songs", SongLive, :index
      live "/songs/:id", SongLive, :show
    end
    live "/parent", ParentLive
  end

  scope "/admin", AppWeb.Admin do
    live "/", DashLive
  end
end
'''

SONG_LIVE = '''defmodule AppWeb.SongLive do
  use AppWeb, {:live_view, container: {:div, []}}

  alias App.Songs

  def render(assigns) do
    ~H"""
    <div id="songs" phx-hook="Sortable" data-drop={@sortable_drop}>
      <button phx-click="delete" phx-value-id={@id}>Delete</button>
      <button phx-click={js_play(@own?)}>Play</button>
      <a phx-click={JS.patch("/songs")}>All</a>
      <button phx-click={JS.toggle(to: "#menu")}>Menu</button>
      <button phx-click={JS.push("save", target: "#song-form", value: %{kind: "x"})}>Save</button>
      <button phx-click="missing">Broken</button>
      <button phx-click="lv:clear-flash">x</button>
      <form phx-auto-recover="ignore"></form>
      <.live_component module={AppWeb.FormComponent} id="song-form" />
      <.list sortable_drop={@own? && "row_dropped"} />
      <div id="player" phx-hook="Player"></div>
      <.modal on_cancel={JS.push("go")} on_close={JS.push(@ev)} />
    </div>
    """
  end

  defp js_play(own?) do
    if own? do
      JS.push("play")
    else
      JS.show(to: "#nope")
    end
  end

  def handle_event("delete", %{"id" => id}, socket) do
    case Songs.delete(id) do
      {:ok, _} ->
        {:noreply, put_flash(socket, :info, "gone")}

      {:error, _} ->
        {:noreply, socket}
    end
  end

  def handle_event("play", _params, socket) do
    {:noreply, push_event(socket, "play", %{})}
  end

  def handle_event("row_dropped", %{"id" => id, "kind" => "song"}, socket) when is_binary(id) do
    {:noreply, socket}
  end

  def handle_event("ended", _, socket), do: {:noreply, socket}

  def handle_event("orphan", _, socket), do: {:noreply, socket}

  def handle_event("go", _, socket), do: {:noreply, socket}

  def handle_info({:deleted, _id}, socket), do: {:noreply, push_event(socket, "removed", %{})}
end
'''

FORM_COMPONENT = '''defmodule AppWeb.FormComponent do
  use AppWeb, :live_component

  def handle_event("save", %{"song" => params}, socket) do
    {:noreply, assign(socket, :params, params)}
  end
end
'''

FORM_TEMPLATE = '''<form id="song-form-el" phx-submit="save" phx-target={@myself}>
  <input name="song[title]" />
</form>
'''

PARENT_LIVE = '''defmodule AppWeb.ParentLive do
  use AppWeb, :live_view

  def render(assigns) do
    ~H"""
    <%= live_render(@socket, SongLive, id: "sticky") %>
    <%= live_component(AppWeb.RowComponent, id: "row-1") %>
    <button phx-click={JS.push("go", target: "#nowhere")}>x</button>
    <button phx-click={JS.push("go", target: @target)}>y</button>
    <button phx-click={JS.push("ping")}>p</button>
    <div data-drop="row_dropped" phx-hook="Sortable"></div>
    <button phx-click={shared_push()}>s</button>
    <button phx-click={loop_push(1)}>l</button>
    <button phx-click={JS.push("lv:clear-flash") |> JS.push("go", target: @myself)}>c</button>
    <.live_component module={AppWeb.InnerComponent} id="inner" />
    """
  end

  def handle_event("ping", _, socket), do: {:noreply, notify(socket)}

  defp notify(socket), do: push_event(socket, "pong", %{})
end
'''

HELPERS = '''defmodule AppWeb.Helpers do
  @moduledoc """
  <button phx-click="not_a_trigger">doc</button>
  """

  def shared_push, do: JS.push("go")

  def loop_push(x), do: loop_push(x)
end
'''

INNER_COMPONENT = '''defmodule AppWeb.InnerComponent do
  use AppWeb, :live_component

  def render(assigns) do
    ~H"""
    <.live_component module={AppWeb.RowComponent} id="row-2" />
    <.live_component module={AppWeb.InnerComponent} id="again" />
    """
  end
end
'''

LOOSE = '''def handle_event("loose", _, socket), do: socket
'''

ROW_COMPONENT = '''defmodule AppWeb.RowComponent do
  use AppWeb, :live_component

  def render(assigns) do
    ~H"""
    <button phx-click="go">go</button>
    """
  end
end
'''

UNUSED_COMPONENT = '''defmodule AppWeb.UnusedComponent do
  use Phoenix.LiveComponent

  def render(assigns), do: ~H"<p>x</p>"
end
'''

NAV = '''defmodule AppWeb.Nav do
  use Phoenix.Component

  def on_mount(:default, _params, _session, socket) do
    {:cont, attach_hook(socket, :ping, :handle_event, &handle_event/3)}
  end

  defp handle_event("ping", _params, socket), do: {:halt, socket}
end
'''

SONGS = '''defmodule App.Songs do
  alias App.Repo

  def delete(id) do
    Repo.delete(id)
    Phoenix.PubSub.broadcast(App.PubSub, "songs",
      {:deleted, id})
    audit(id)
  end

  defp audit(id) do
    File.rm!(id)
    audit(id)
    bcast({:audited, id})
  end

  defp bcast(msg), do: Phoenix.PubSub.broadcast(App.PubSub, "songs", msg)
end
'''

APP_JS = '''window.addEventListener("phx:boot", () => {})
let Hooks = {}

Hooks.Player = {
  mounted(){
    this.handleEvent("play", () => this.el.play())
    this.pushEvent("ended", {})
  }
}

Hooks.Sortable = {
  mounted(){
    this.pushEvent(this.el.dataset["drop"], {id: 1})
  }
}

Hooks.Ping = {
  mounted(){ this.pushEvent("ping", {}) }
}

Hooks.Unused = {
  mounted(){ channel.push("shout", {}) }
}
'''

LAYOUT = '''<main>
  <div phx-hook="Ping"></div>
  <%= @inner_content %>
</main>
'''

LAYOUTS = '''defmodule AppWeb.Layouts do
  use AppWeb, :html

  embed_templates "layouts/*"
end
'''

FILES = {
    "lib/app_web/router.ex": ROUTER,
    "lib/app_web/live/song_live.ex": SONG_LIVE,
    "lib/app_web/live/form_component.ex": FORM_COMPONENT,
    "lib/app_web/live/form_component.html.heex": FORM_TEMPLATE,
    "lib/app_web/live/unused_component.ex": UNUSED_COMPONENT,
    "lib/app_web/live/parent_live.ex": PARENT_LIVE,
    "lib/app_web/live/row_component.ex": ROW_COMPONENT,
    "lib/app_web/helpers.ex": HELPERS,
    "lib/app_web/live/inner_component.ex": INNER_COMPONENT,
    "lib/loose.exs": LOOSE,
    "lib/app_web/nav.ex": NAV,
    "lib/app_web/components/layouts.ex": LAYOUTS,
    "lib/app_web/components/layouts/app.html.heex": LAYOUT,
    "lib/app/songs.ex": SONGS,
    "assets/js/app.js": APP_JS,
}


def _line(text: str, needle: str, nth: int = 1) -> int:
    seen = 0
    for k, line in enumerate(text.split("\n"), 1):
        if needle in line:
            seen += 1
            if seen == nth:
                return k
    raise AssertionError(f"{needle!r} not in fixture")


def _write_app(root: Path) -> None:
    for rel, text in FILES.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


def _fn(path: str, name: str, start: int, end: int) -> dict[str, Any]:
    return {"id": f"elixir:{path}:{start}-{end}:{name}:function", "kind": "function",
            "language": "elixir", "path": path, "name": name,
            "span": {"start_line": start, "end_line": end}}


def _ext(module: str | None, name: str) -> str:
    return f"elixir:{module or 'external'}:0-0:{name}:external_symbol"


def _call(src: dict[str, Any], dst: str, line: int, module: str | None = None,
          name: str | None = None) -> dict[str, Any]:
    edge: dict[str, Any] = {"type": "calls", "src": src["id"], "dst": dst, "line": line}
    if name is not None:
        edge["dst_ref"] = {"lang": "elixir", "module_path": module, "name": name}
    return edge


def _survey() -> dict[str, Any]:
    live = "lib/app_web/live/song_live.ex"
    songs = "lib/app/songs.ex"
    handle = _fn(live, "AppWeb.SongLive.handle_event", _line(SONG_LIVE, 'handle_event("delete"'),
                 _line(SONG_LIVE, 'handle_event("orphan"'))
    delete = _fn(songs, "App.Songs.delete", 4, 9)
    audit = _fn(songs, "App.Songs.audit", 11, 15)
    bcast_line = _line(SONGS, "defp bcast")
    bcast = _fn(songs, "App.Songs.bcast", bcast_line, bcast_line)
    module = {"id": f"elixir:{live}:1-{len(SONG_LIVE.splitlines())}:AppWeb.SongLive:module",
              "kind": "module", "language": "elixir", "path": live, "name": "AppWeb.SongLive",
              "span": {"start_line": 1, "end_line": len(SONG_LIVE.splitlines())}}
    parent = "lib/app_web/live/parent_live.ex"
    ping_line = _line(PARENT_LIVE, 'handle_event("ping"')
    notify_line = _line(PARENT_LIVE, "defp notify")
    p_handle = _fn(parent, "AppWeb.ParentLive.handle_event", ping_line, ping_line)
    p_notify = _fn(parent, "AppWeb.ParentLive.notify", notify_line, notify_line)
    info_line = _line(SONG_LIVE, "def handle_info")
    info = _fn(live, "AppWeb.SongLive.handle_info", info_line, info_line)
    nodes = [handle, delete, audit, bcast, module, p_handle, p_notify, info,
             {"id": "javascript:assets/js/app.js:1-1:x:function", "kind": "function",
              "language": "javascript", "path": "assets/js/app.js", "name": "x",
              "span": {"start_line": 1, "end_line": 1}}]
    edges = [
        _call(handle, delete["id"], _line(SONG_LIVE, "case Songs.delete(id)")),
        _call(handle, _ext(None, "put_flash"), _line(SONG_LIVE, "put_flash(socket"),
              None, "put_flash"),
        _call(handle, _ext(None, "push_event"), _line(SONG_LIVE, 'push_event(socket, "play"'),
              None, "push_event"),
        _call(handle, _ext(None, "assign"), _line(SONG_LIVE, 'handle_event("ended"'),
              None, "assign"),
        _call(delete, _ext("App.Repo", "delete"), 5, "App.Repo", "delete"),
        _call(delete, _ext(None, "broadcast"), 6),
        _call(delete, audit["id"], 8),
        _call(audit, _ext("File", "rm!"), 12, "File", "rm!"),
        _call(audit, audit["id"], 13),
        _call(audit, audit["id"], 13),  # the same call twice: counted once
        _call(audit, bcast["id"], 14),
        _call(bcast, _ext("Phoenix.PubSub", "broadcast"), bcast_line, "Phoenix.PubSub", "broadcast"),
        {"type": "imports", "src": handle["id"], "dst": delete["id"], "line": 1},
        _call(p_handle, p_notify["id"], ping_line),
        _call(p_notify, _ext(None, "push_event"), notify_line, None, "push_event"),
        _call(info, p_notify["id"], info_line),
    ]
    return {"nodes": nodes, "edges": edges}


@pytest.fixture()
def app(tmp_path: Path) -> Path:
    _write_app(tmp_path)
    return tmp_path


@pytest.fixture()
def ui_map(app: Path) -> dict[str, Any]:
    return build_ui_map(app, _survey())


def _trigger(ui_map: dict[str, Any], **want: Any) -> dict[str, Any]:
    hits = [t for t in ui_map["triggers"] if all(t.get(k) == v for k, v in want.items())]
    assert len(hits) == 1, (want, [(t.get("event"), t["file"], t["line"]) for t in ui_map["triggers"]])
    return hits[0]


# =============================================================================
# The map
# =============================================================================


class TestMapShape:
    def test_schema_and_framework(self, ui_map: dict[str, Any]) -> None:
        assert ui_map["schema"] == SCHEMA
        assert ui_map["frameworks"] == ["phoenix_live_view"]
        assert ui_map["commit"] is None and ui_map["dirty"] is None  # not a git repo
        assert ui_map["inputs"] == len(FILES)
        json.dumps(ui_map)  # plain JSON all the way down

    def test_every_trigger_says_how_it_was_found(self, ui_map: dict[str, Any]) -> None:
        for t in ui_map["triggers"]:
            assert t["how_found"], t
            assert t["confidence"] in ("high", "medium", "low", "none")
            assert t["id"].startswith("t")

    def test_no_phoenix_means_an_empty_map(self, tmp_path: Path) -> None:
        (tmp_path / "a.js").write_text("console.log(1)\n")
        m = build_ui_map(tmp_path, None)
        assert m["frameworks"] == [] and m["triggers"] == [] and m["handlers"] == {}


class TestTriggers:
    def test_literal_binding_goes_to_the_owning_live_view(self, ui_map: dict[str, Any]) -> None:
        t = _trigger(ui_map, event="delete")
        assert t["kind"] == "server_event" and t["tag"] == "button"
        assert t["owner"] == "AppWeb.SongLive" and t["confidence"] == "high"
        line = _line(SONG_LIVE, 'handle_event("delete"')
        assert t["handlers"] == [f"h:SongLive:delete:{line}"]

    def test_helper_js_push_is_followed(self, ui_map: dict[str, Any]) -> None:
        t = _trigger(ui_map, event="play")
        assert t["pushes"][0]["via"] == ["js_play"]
        assert any("helper js_play" in h for h in t["how_found"])

    def test_target_by_dom_id_reaches_the_component(self, ui_map: dict[str, Any]) -> None:
        save = [t for t in ui_map["triggers"] if t.get("event") == "save"]
        by_file = {t["file"].rsplit("/", 1)[-1]: t for t in save}
        js = by_file["song_live.ex"]
        assert js["target"] == "#song-form" and js["confidence"] == "high"
        assert js["pushes"][0]["value_keys"] == ["kind"]
        assert js["handlers"] == ["h:FormComponent:save:4"]
        myself = by_file["form_component.html.heex"]
        assert myself["target"] == "{@myself}" or myself["target"] == "@myself"
        assert myself["handlers"] == ["h:FormComponent:save:4"]
        assert myself["owner"] == "AppWeb.FormComponent"

    def test_patch_client_only_builtin(self, ui_map: dict[str, Any]) -> None:
        kinds = {t["kind"] for t in ui_map["triggers"] if t["file"].endswith("song_live.ex")}
        assert {"patch", "client_only", "builtin"} <= kinds
        assert not any(t["attribute"] == "phx-auto-recover" for t in ui_map["triggers"])

    def test_unhandled_event_is_reported(self, ui_map: dict[str, Any]) -> None:
        t = _trigger(ui_map, event="missing")
        assert t["handlers"] == [] and t["confidence"] == "none"
        assert [u["event"] for u in ui_map["checks"]["unhandled_events"]] == ["missing"]
        assert ui_map["trigger_counts"]["unresolved"] == 1

    def test_hook_push_resolves_through_its_element(self, ui_map: dict[str, Any]) -> None:
        t = _trigger(ui_map, event="ended")
        assert t["attribute"] == "hook:Player" and t["owner"] == "AppWeb.SongLive"
        assert t["confidence"] == "high"

    def test_dataset_named_event_is_traced_to_the_render_site(self, ui_map: dict[str, Any]) -> None:
        t = _trigger(ui_map, event="row_dropped", file="lib/app_web/live/song_live.ex")
        assert t["attribute"] == "hook:Sortable"
        assert t["confidence"] == "medium"
        assert t["handlers"] and t["handlers"][0].startswith("h:SongLive:row_dropped:")

    def test_lifecycle_hook_takes_ping(self, ui_map: dict[str, Any]) -> None:
        t = _trigger(ui_map, event="ping", attribute="hook:Ping")
        # The layout's LiveView is not known, so any LiveView's "ping" is a
        # candidate beside the lifecycle hook.
        assert "h:Nav:ping:8" in t["handlers"]
        assert t["confidence"] == "low"
        assert ui_map["handlers"]["h:Nav:ping:8"]["lifecycle_hook"] is True
        assert ui_map["handlers"]["h:Nav:ping:8"]["private"] is True

    def test_lifecycle_hook_alone_is_medium(self, app: Path) -> None:
        (app / "lib/app_web/live/parent_live.ex").unlink()
        m = build_ui_map(app, None)
        t = _trigger(m, event="ping", attribute="hook:Ping")
        assert t["handlers"] == ["h:Nav:ping:8"] and t["confidence"] == "medium"


class TestResolutionEdges:
    def _parent(self, ui_map: dict[str, Any], **want: Any) -> dict[str, Any]:
        return _trigger(ui_map, file="lib/app_web/live/parent_live.ex", **want)

    def test_live_render_and_live_component_ids(self, ui_map: dict[str, Any]) -> None:
        ids = ui_map["lookup"]["by_dom_id"]
        assert ids["sticky"] == "AppWeb.SongLive"  # alias resolved
        assert ids["row-1"] == "AppWeb.RowComponent"

    def test_unknown_and_computed_targets_fall_back_by_name(self, ui_map: dict[str, Any]) -> None:
        nowhere = self._parent(ui_map, target="#nowhere")
        computed = self._parent(ui_map, target="@target")
        for t in (nowhere, computed):
            assert t["confidence"] == "low" and t["handlers"]
        assert any("names no element id" in h for h in nowhere["how_found"])
        assert any("computed" in h for h in computed["how_found"])

    def test_component_without_target_goes_to_its_live_view(self, ui_map: dict[str, Any]) -> None:
        t = _trigger(ui_map, file="lib/app_web/live/row_component.ex")
        assert any("renders it" in h for h in t["how_found"])
        assert t["confidence"] == "low"  # ParentLive has no "go": the name fallback

    def test_hook_beside_a_resolved_handler(self, ui_map: dict[str, Any]) -> None:
        t = self._parent(ui_map, event="ping")
        assert t["handlers"][0].startswith("h:ParentLive:ping:")
        assert "h:Nav:ping:8" in t["handlers"]
        assert any("also sees" in h for h in t["how_found"])

    def test_reply_from_a_called_function(self, ui_map: dict[str, Any]) -> None:
        h = next(h for h in ui_map["handlers"].values()
                 if h["module"] == "AppWeb.ParentLive" and h["event"] == "ping")
        assert [(r["push_event"], r["via"]) for r in h["replies"]] == [("pong", ["notify"])]

    def test_literal_data_attribute_names_the_event(self, ui_map: dict[str, Any]) -> None:
        t = self._parent(ui_map, event="row_dropped")
        assert any('data-drop="row_dropped"' in h for h in t["how_found"])


class TestFixtureCorners:
    def test_component_attribute_push(self, ui_map: dict[str, Any]) -> None:
        t = _trigger(ui_map, attribute="on_cancel")
        assert t["how_found"][0] == "passed to component attribute on_cancel"
        assert t["event"] == "go" and t["confidence"] == "high"
        assert not any(x["attribute"] == "on_close" for x in ui_map["triggers"])

    def test_helper_in_another_module(self, ui_map: dict[str, Any]) -> None:
        line = _line(PARENT_LIVE, "shared_push()")
        t = _trigger(ui_map, file="lib/app_web/live/parent_live.ex", line=line)
        assert t["event"] == "go"
        assert any("helper shared_push" in h for h in t["how_found"])

    def test_recursive_helper_finds_nothing(self, ui_map: dict[str, Any]) -> None:
        line = _line(PARENT_LIVE, "loop_push(1)")
        t = _trigger(ui_map, file="lib/app_web/live/parent_live.ex", line=line)
        assert t["kind"] == "client_only"

    def test_builtin_beside_a_real_push(self, ui_map: dict[str, Any]) -> None:
        line = _line(PARENT_LIVE, "lv:clear-flash")
        t = _trigger(ui_map, file="lib/app_web/live/parent_live.ex", line=line)
        assert t["kind"] == "server_event" and t["event"] == "lv:clear-flash"
        assert [p["event"] for p in t["pushes"]] == ["lv:clear-flash", "go"]

    def test_doc_strings_are_not_templates(self, ui_map: dict[str, Any]) -> None:
        assert not any(t.get("event") == "not_a_trigger" for t in ui_map["triggers"])

    def test_nested_component_renderers(self, ui_map: dict[str, Any]) -> None:
        t = _trigger(ui_map, file="lib/app_web/live/row_component.ex")
        assert any("renders it" in h for h in t["how_found"])

    def test_loose_def_outside_a_module_is_skipped(self, ui_map: dict[str, Any]) -> None:
        assert not any(h["event"] == "loose" for h in ui_map["handlers"].values())

    def test_broadcast_message_read_at_the_call_site(self, ui_map: dict[str, Any]) -> None:
        h = next(h for h in ui_map["handlers"].values() if h["event"] == "delete")
        tags = [fx["message_tags"] for fx in h["effects"] if fx["kind"] == "broadcast"]
        assert [":audited"] in tags

    def test_helper_depth_limit(self, app: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import hypergumbo_core.ui_map.build as build

        monkeypatch.setattr(build, "MAX_HELPER_DEPTH", 0)
        m = build_ui_map(app, None)
        assert not any(t.get("event") == "play" and t["attribute"] == "phx-click"
                       for t in m["triggers"])

    def test_unclosed_attribute_value(self, tmp_path: Path) -> None:
        (tmp_path / "x.html.heex").write_text('<a phx-click={oops\n')
        assert build_ui_map(tmp_path, None)["triggers"] == []

    def test_alias_resolution(self, tmp_path: Path) -> None:
        mods = {
            "a/row.ex": "defmodule App.A.Row do\nend\n",
            "b/row.ex": "defmodule App.B.Row do\nend\n",
            "a/page.ex": "defmodule App.A.Page do\n  x = 1\nend\n",
        }
        for rel, text in mods.items():
            (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / rel).write_text(text)
        b = UiMapBuilder(tmp_path, None)
        b.read_sources()
        assert b._resolve_module_name("Row", "a/page.ex", 2) == "App.A.Row"
        assert b._resolve_module_name("Nope", "a/page.ex", 2) == "Nope"
        assert b._resolve_module_name("Nope", "none.ex", 2) == "Nope"


class TestHandlers:
    def test_clauses_are_split(self, ui_map: dict[str, Any]) -> None:
        events = sorted(h["event"] for h in ui_map["handlers"].values()
                        if h["module"] == "AppWeb.SongLive")
        assert events == ["delete", "ended", "go", "orphan", "play", "row_dropped"]

    def test_params_and_guard(self, ui_map: dict[str, Any]) -> None:
        h = next(h for h in ui_map["handlers"].values() if h["event"] == "row_dropped")
        assert h["param_keys"] == ["id", "kind"]
        assert h["param_literals"] == {"kind": "song"}
        assert h["guard"] == "is_binary(id)"

    def test_cascade_effects_and_branches(self, ui_map: dict[str, Any]) -> None:
        h = next(h for h in ui_map["handlers"].values() if h["event"] == "delete")
        assert [b["head"] for b in h["branches"]] == ["{:ok, _}", "{:error, _}"]
        kinds = {fx["kind"] for fx in h["effects"]}
        assert {"db_delete", "broadcast", "file_delete", "flash"} <= kinds
        bcast = next(fx for fx in h["effects"] if fx["kind"] == "broadcast")
        assert bcast["call"] == "PubSub.broadcast"
        assert bcast["receivers"][0]["module"] == "AppWeb.SongLive"
        # What the receiver pushes to its browser: its own push_event, and one
        # through a helper it calls.
        assert bcast["receivers"][0]["pushes"] == ["pong", "removed"]
        assert ":deleted" in bcast["message_tags"]
        flash = next(fx for fx in h["effects"] if fx["kind"] == "flash")
        assert flash["branch"] == 0 and flash["irreversible"] is False
        call = h["calls"][0]
        assert call["function"] == "App.Songs.delete"
        audit = call["calls"][0]
        assert audit["calls"][0]["folded"] is True
        assert audit["calls"][0]["fold_reason"] == "recursive"

    def test_reply_push_event_names_its_js_receiver(self, ui_map: dict[str, Any]) -> None:
        h = next(h for h in ui_map["handlers"].values() if h["event"] == "play")
        assert [r["push_event"] for r in h["replies"]] == ["play"]
        assert h["replies"][0]["js_receivers"] == [f"assets/js/app.js:{_line(APP_JS, 'handleEvent')}"]

    def test_no_survey_means_no_cascade(self, app: Path) -> None:
        m = build_ui_map(app, None)
        h = next(h for h in m["handlers"].values() if h["event"] == "delete")
        assert h["calls"] == [] and any("no function here" in x for x in h["how_found"])
        play = next(h for h in m["handlers"].values() if h["event"] == "play")
        assert play["replies"][0]["push_event"] == "play"

    def test_depth_fold(self, app: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import hypergumbo_core.ui_map.build as build

        monkeypatch.setattr(build, "MAX_CASCADE_DEPTH", 1)
        m = build_ui_map(app, _survey())
        h = next(h for h in m["handlers"].values() if h["event"] == "delete")
        assert h["calls"][0]["fold_reason"] == "depth"


class TestTablesAndChecks:
    def test_routes(self, ui_map: dict[str, Any]) -> None:
        pats = {(r["pattern"], r["live_view"], r["action"]) for r in ui_map["routes"]}
        assert ("/songs", "AppWeb.SongLive", "index") in pats
        assert ("/songs/:id", "AppWeb.SongLive", "show") in pats
        assert ("/admin", "AppWeb.Admin.DashLive", None) in pats
        assert ("/parent", "AppWeb.ParentLive", None) in pats

    def test_lookup_tables(self, ui_map: dict[str, Any]) -> None:
        lk = ui_map["lookup"]
        assert len(lk["by_event"]["save"]) == 1
        assert "AppWeb.SongLive|delete" in lk["by_module_event"]
        assert lk["by_route_event"] == lk["by_module_event"]
        assert lk["by_dom_id"]["song-form"] == "AppWeb.FormComponent"
        assert set(lk["by_hook"]) == {"Player", "Sortable", "Ping"}
        assert len(lk["by_trigger_event"]["save"]) == 2

    def test_checks(self, ui_map: dict[str, Any]) -> None:
        untriggered = [u["event"] for u in ui_map["checks"]["untriggered_handlers"]]
        assert untriggered == ["orphan"]
        unrendered = [u["module"] for u in ui_map["checks"]["unrendered_components"]]
        assert unrendered == ["AppWeb.UnusedComponent"]

    def test_hook_table(self, ui_map: dict[str, Any]) -> None:
        player = ui_map["hooks"]["Player"]
        assert player["sends"] == ["ended"] and player["receives"] == ["play"]
        assert player["used_by"] == ["AppWeb.SongLive"]
        assert ui_map["hooks"]["Ping"]["used_by"] == ["AppWeb.Layouts"]


class TestProvenance:
    def _git(self, root: Path, *args: str) -> None:
        git = shutil.which("git")
        assert git is not None
        subprocess.run([git, "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t",
                        *args], check=True, capture_output=True)

    def test_commit_and_dirty(self, app: Path) -> None:
        self._git(app, "init", "-q")
        self._git(app, "add", "-A")
        self._git(app, "commit", "-qm", "x")
        m = build_ui_map(app, None)
        assert m["commit"] and len(m["commit"]) == 40 and m["dirty"] is False
        (app / "lib/app/songs.ex").write_text(SONGS + "\n# edited\n")
        assert build_ui_map(app, None)["dirty"] is True

    def test_untracked_input_is_dirty(self, app: Path) -> None:
        self._git(app, "init", "-q")
        self._git(app, "add", "lib")
        self._git(app, "commit", "-qm", "x")
        commit, dirty = source_state(app, {"assets/js/app.js": "0" * 40})
        assert commit and dirty is True

    def test_blob_sha1_matches_git(self) -> None:
        assert blob_sha1(b"") == "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
        assert blob_sha1(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a"


class TestCli:
    def test_ui_map_command_writes_the_map(self, app: Path, tmp_path: Path,
                                           capsys: pytest.CaptureFixture[str]) -> None:
        from hypergumbo_core.cli import main

        survey = tmp_path / "survey.json"
        survey.write_text(json.dumps({"schema_version": "1.0", **_survey()}))
        out = tmp_path / "out" / "ui_map.json"
        out.parent.mkdir()
        rc = main(["ui-map", str(app), "--input", str(survey), "--out", str(out)])
        assert rc == 0
        m = json.loads(out.read_text())
        assert m["schema"] == SCHEMA and m["handlers"]
        assert "triggers" in capsys.readouterr().err

    def test_empty_map_says_so(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        from hypergumbo_core.cli import main

        repo = tmp_path / "r"
        repo.mkdir()
        (repo / "a.js").write_text("1\n")
        survey = tmp_path / "survey.json"
        survey.write_text(json.dumps({"schema_version": "1.0", "nodes": [], "edges": []}))
        rc = main(["ui-map", str(repo), "--input", str(survey), "--out", str(tmp_path / "m.json")])
        assert rc == 0
        assert "no Phoenix LiveView" in capsys.readouterr().err


# =============================================================================
# Readers
# =============================================================================


class TestSourceText:
    def test_matching_close_skips_strings(self) -> None:
        t = 'f(")", [1, {2}], \'(\')'
        assert matching_close(t, 1) == len(t) - 1
        assert matching_close("(]", 0) == -1
        assert matching_close("(((", 0) == -1
        assert matching_close('("""a)"""x)', 0) == 10
        assert matching_close("(don't\n)", 0) == 7
        assert matching_close('("a\\"b")', 0) == 7
        assert split_top_level('"abc') == ['"abc']

    def test_split_top_level(self) -> None:
        assert split_top_level('a, f(b, c), "d,e", [1, 2]') == ["a", "f(b, c)", '"d,e"', "[1, 2]"]
        assert split_top_level("") == []

    def test_lines(self) -> None:
        s = SourceText("x", "a\nbb\nccc")
        assert s.line_of(0) == 1 and s.line_of(3) == 2 and s.line_of(5) == 3
        assert s.offset_of(3) == 5 and s.offset_of(99) == 5
        assert s.line_text(2) == "bb" and s.line_text(9) == ""
        assert s.span_text(1, 2) == "a\nbb"

    def test_enclosing_tag(self) -> None:
        t = '<button id="b" phx-click={JS.push("x", value: %{a: 1})} disabled>'
        tag = enclosing_tag(t, t.index("phx-click"))
        assert tag is not None and tag.name == "button"
        assert tag.attrs["id"] == '"b"' and tag.attrs["phx-click"].startswith("{JS.push")
        assert enclosing_tag("no tag here", 3) is None
        assert enclosing_tag("< x", 2) is None
        tag2 = enclosing_tag('<.c {@rest} a="1" />', 6)
        assert tag2 is not None and tag2.attrs == {"a": '"1"'}
        tag3 = enclosing_tag('<a b={unclosed', 3)
        assert tag3 is not None and tag3.attrs["b"] == "{unclosed"
        tag4 = enclosing_tag('<a b="open', 3)
        assert tag4 is not None and tag4.attrs["b"] == '"open'
        tag5 = enclosing_tag('<a {unclosed', 3)
        assert tag5 is not None
        tag6 = enclosing_tag("<a b= c>", 3)
        assert tag6 is not None and tag6.attrs == {}
        assert enclosing_tag("<% x %> <p a=\"1\">", 12) is not None
        tag7 = enclosing_tag('<a b={x} c="1">', 10)
        assert tag7 is not None and tag7.attrs == {"b": "{x}", "c": '"1"'}

    def test_literal_string(self) -> None:
        assert literal_string('"x"') == "x" and literal_string('{"x"}') == "x"
        assert literal_string("@x") is None and literal_string('"a#{b}"') is None

    def test_js_pushes(self) -> None:
        ps = js_pushes('JS.push("a", target: @myself) |> JS.push("b", target: "#c", '
                       'value: %{"k" => 1, j: 2}) |> JS.push(name) |> JS.push()')
        assert [(p.event, p.target, p.value_keys) for p in ps] == [
            ("a", "@myself", []), ("b", "#c", ["k", "j"])]

    def test_navigations_and_helpers(self) -> None:
        assert js_navigations('JS.patch("/a") |> JS.navigate("/b")') == ["patch", "navigate"]
        assert called_helpers("if x(a), do: y(b), else: x(c) |> Mod.f(d)") == ["x", "y"]

    def test_map_literals(self) -> None:
        assert map_literal_keys("x") == []
        assert map_literal_entries("x") == {}
        assert map_literal_entries('%{"a" => a, b: "c", _rest}') == {"a": "a", "b": '"c"'}
        assert literal_value('"x"') == "x"
        assert literal_value('["a", "b"]') == ["a", "b"]
        assert literal_value("[]") == []
        assert literal_value("x") is None

    def test_function_clauses(self) -> None:
        src = SourceText("f.ex", SONG_LIVE)
        clauses = function_clauses(src)
        names = [c.name for c in clauses]
        assert names.count("handle_event") == 6 and "js_play" in names
        one = next(c for c in clauses if c.name == "handle_event" and c.args[0] == '"ended"')
        assert one.start_line == one.end_line
        capped = function_clauses(src, {one.start_line: one.start_line})
        assert next(c for c in capped if c.start_line == one.start_line).end_line == one.start_line
        assert function_clauses(SourceText("g.ex", "  def x, do: 1\n"))[0].args == []
        assert function_clauses(SourceText("g.ex", "  def x(a\n"))[0].args == []
        assert function_clauses(SourceText("g.ex", "  def x (a), do: a\n"))[0].args == ["a"]

    def test_branches(self) -> None:
        src = SourceText("f.ex", SONG_LIVE)
        start = _line(SONG_LIVE, "defp js_play")
        bs = first_level_branches(src, start, start + 6)
        assert [b.head for b in bs] == ["if own?", "else of if own?"]
        assert branch_of(bs, start + 2) == 0 and branch_of(bs, start + 4) == 1
        assert branch_of(bs, 1) is None
        one_arm = SourceText("g.ex", "def f do\n  unless x do\n    y\n  end\nend\n")
        assert [b.head for b in first_level_branches(one_arm, 1, 5)] == ["unless x"]
        assert first_level_branches(SourceText("h.ex", "def f do\n  y\nend\n"), 1, 3) == []


class TestEffects:
    @pytest.mark.parametrize(("module", "name", "kind"), [
        ("LiveBeats.Repo", "one", "db_read"),
        ("Repo", "insert!", "db_write"),
        ("Repo", "delete_all", "db_delete"),
        ("Repo", "transaction", "db_transaction"),
        ("Ecto.Multi", "run", "db_write"),
        ("File", "rm_rf", "file_delete"),
        ("System", "cmd", "external_program"),
        ("Phoenix.PubSub", "broadcast!", "broadcast"),
        (None, "push_event", "push_to_browser"),
        (None, "put_flash", "flash"),
        ("Enum", "map", None),
        (None, "assign", None),
        ("Mod", "send", None),
    ])
    def test_kinds(self, module: str | None, name: str, kind: str | None) -> None:
        assert effect_kind(module, name) == kind

    def test_module_from_line(self) -> None:
        assert module_from_line("  Repo.one(q)", "one") == "Repo"
        assert module_from_line("  x |> Repo.update_all([])", "update_all") == "Repo"
        assert module_from_line("  one(q)", "one") is None
        assert short_call("A.B.Repo", "one") == "Repo.one" and short_call(None, "x") == "x"


class TestBuilderPieces:
    def test_message_tags(self) -> None:
        assert _message_tags("broadcast!(id, %Events.Play{song: s})") == ["Play"]
        assert _message_tags("broadcast(ps, t, {:deleted, id})") == [":deleted"]

    def test_call_text_spans_lines(self) -> None:
        src = SourceText("s.ex", SONGS)
        assert "{:deleted, id}" in _call_text(src, 6, "broadcast")
        assert _call_text(src, 5, "nothing") == src.line_text(5)
        assert _call_text(SourceText("t.ex", "f(\n"), 1, "f") == "f("

    def test_graph_ignores_non_elixir_and_non_calls(self) -> None:
        g = Graph.from_survey(_survey())
        assert "assets/js/app.js" not in g.functions_by_path
        assert all(e["type"] == "calls" for es in g.out_calls.values() for e in es)
        assert g.function_at("lib/app/songs.ex", 99) is None

    def test_receiver_pushes_are_read_once_per_clause(self, app: Path) -> None:
        b = UiMapBuilder(app, _survey())
        b.read_sources()
        _mod, clause, src = b.info_clauses[0]
        first = b._receiver_pushes(clause, src)
        assert b._receiver_pushes(clause, src) is first

    def test_module_kinds_without_a_survey(self, app: Path) -> None:
        b = UiMapBuilder(app, None)
        b.read_sources()
        kinds = {m.name: m.kind for mods in b.modules.values() for m in mods}
        assert kinds["AppWeb.SongLive"] == "live_view"
        assert kinds["AppWeb.FormComponent"] == "live_component"
        assert kinds["AppWeb.Router"] == "router"
        assert kinds["AppWeb.Nav"] == "component"
        assert kinds["App.Songs"] == "other"
