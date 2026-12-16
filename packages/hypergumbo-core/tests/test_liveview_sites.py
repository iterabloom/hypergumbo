# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for liveview_sites: Phoenix event sites by side, and the wire rule."""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.liveview_sites import (
    CHANNEL,
    CLIENT,
    LIVEVIEW,
    SERVER,
    Site,
    crosses_the_wire,
    detect_sites,
)


def _kinds(sites: list[Site]) -> list[tuple[str, str, str, str, str]]:
    return [(s.role, s.side, s.protocol, s.event, s.pattern_type) for s in sites]


class TestElixirServerSites:
    def test_piped_push_event_is_a_server_send(self) -> None:
        src = 'def x(socket), do: {:noreply, socket |> push_event("play", %{})}\n'
        assert _kinds(detect_sites(src, "elixir")) == [
            ("send", SERVER, LIVEVIEW, "play", "push_event")]

    def test_module_qualified_piped_push_event(self) -> None:
        src = 'socket |> Phoenix.LiveView.push_event("stop", %{})\n'
        assert [s.event for s in detect_sites(src, "elixir")] == ["stop"]

    def test_direct_push_event(self) -> None:
        src = 'push_event(socket, "refresh", %{})\n'
        assert _kinds(detect_sites(src, "elixir")) == [
            ("send", SERVER, LIVEVIEW, "refresh", "push_event")]

    def test_defp_handle_event_is_a_receive(self) -> None:
        """``attach_hook`` callbacks are usually private."""
        src = 'defp handle_event("ping", %{"rtt" => rtt}, socket) do\n'
        assert _kinds(detect_sites(src, "elixir")) == [
            ("receive", SERVER, LIVEVIEW, "ping", "handle_event")]

    def test_handle_in_and_piped_push(self) -> None:
        src = (
            'def handle_in("hi", _p, socket) do\n'
            '  {:noreply, socket |> push("hello", %{})}\n'
            'end\n'
        )
        assert _kinds(detect_sites(src, "elixir")) == [
            ("receive", SERVER, CHANNEL, "hi", "handle_in"),
            ("send", SERVER, CHANNEL, "hello", "push"),
        ]

    def test_js_command_push_is_not_a_channel_push(self) -> None:
        src = 'phx-click={JS.push("delete", value: %{id: 1})}\n'
        assert _kinds(detect_sites(src, "elixir")) == [
            ("send", CLIENT, LIVEVIEW, "delete", "js_command_push")]

    def test_endpoint_and_socket_broadcasts(self) -> None:
        src = (
            'MyAppWeb.Endpoint.broadcast!("room:1", "new_msg", %{})\n'
            'broadcast_from!(socket, "typing", %{})\n'
        )
        sites = detect_sites(src, "elixir")
        assert [(s.event, s.topic) for s in sites] == [("new_msg", "room:1"), ("typing", "")]
        assert {s.side for s in sites} == {SERVER}

    def test_sigil_bindings_inside_elixir(self) -> None:
        src = (
            'def render(assigns) do\n'
            '  ~H"""\n'
            '  <form phx-change="validate" phx-submit="save" phx-debounce="300">\n'
            '  """\n'
            'end\n'
        )
        assert _kinds(detect_sites(src, "elixir")) == [
            ("send", CLIENT, LIVEVIEW, "save", "binding"),
            ("send", CLIENT, LIVEVIEW, "validate", "binding"),
        ]


class TestTemplateSites:
    def test_only_event_bindings_count(self) -> None:
        src = (
            '<div phx-hook="Menu" phx-target={@myself} phx-update="stream">\n'
            '<button phx-click="next" phx-disable-with="Saving...">\n'
            '<div phx-window-keydown="close" phx-key="Escape">\n'
            '<a phx-click={hide_modal()}>\n'
            '<form phx-trigger-action={@go} phx-trigger-action="true">\n'
            '<b phx-click="">\n'
        )
        assert [(s.event, s.line) for s in detect_sites(src, "heex")] == [
            ("next", 2), ("close", 3)]

    def test_rendered_js_command_lists_are_not_events(self) -> None:
        src = '<b phx-click="[[&quot;push&quot;]]"></b>\n<i phx-click="[[x]]">'
        assert detect_sites(src, "heex") == []

    def test_eex_and_leex_read_the_same_way(self) -> None:
        for language in ("eex", "leex"):
            sites = detect_sites(b'<a phx-click="go">', language)
            assert [s.event for s in sites] == ["go"]


class TestScriptSites:
    def test_hook_push_and_handle(self) -> None:
        src = (
            'Hooks.Player = {\n'
            '  mounted() {\n'
            '    this.handleEvent("play", ({url}) => this.play(url))\n'
            '    this.pushEvent("next_song_auto")\n'
            "    this.pushEventTo(this.el, 'save', {})\n"
            '    window.addEventListener(`phx:js:exec`, e => run(e))\n'
            '    this.pushEvent(this.el.dataset["drop"], {})\n'
            '  }\n'
            '}\n'
        )
        assert _kinds(detect_sites(src, "javascript")) == [
            ("receive", CLIENT, LIVEVIEW, "play", "js_handle_event"),
            ("send", CLIENT, LIVEVIEW, "next_song_auto", "js_push_event"),
            ("send", CLIENT, LIVEVIEW, "save", "js_push_event"),
            ("receive", CLIENT, LIVEVIEW, "js:exec", "js_window_listener"),
        ]

    def test_channel_client_skips_control_messages(self) -> None:
        src = (
            'let roomChannel = socket.channel("room:lobby")\n'
            'roomChannel.on("new_msg", m => show(m))\n'
            'roomChannel.on("phx_error", () => {})\n'
            'roomChannel.push("new_msg", {body})\n'
            'el.on("click", () => {})\n'
        )
        assert _kinds(detect_sites(src, "typescript")) == [
            ("receive", CLIENT, CHANNEL, "new_msg", "js_channel_on"),
            ("send", CLIENT, CHANNEL, "new_msg", "js_channel_push"),
        ]

    def test_other_languages_give_nothing(self) -> None:
        assert detect_sites(b'push_event(socket, "x", %{})', "python") == []


class TestCrossesTheWire:
    def _site(self, role: str, side: str, protocol: str = LIVEVIEW, event: str = "e") -> Site:
        return Site(role, side, protocol, event, 1, "t")

    def test_server_push_never_reaches_server_handler(self) -> None:
        assert not crosses_the_wire(self._site("send", SERVER), self._site("receive", SERVER))

    def test_browser_send_reaches_server_handler(self) -> None:
        assert crosses_the_wire(self._site("send", CLIENT), self._site("receive", SERVER))

    def test_protocols_do_not_mix(self) -> None:
        assert not crosses_the_wire(self._site("send", SERVER, CHANNEL),
                                    self._site("receive", CLIENT, LIVEVIEW))

    def test_names_must_match_and_roles_must_pair(self) -> None:
        assert not crosses_the_wire(self._site("send", CLIENT),
                                    self._site("receive", SERVER, event="f"))
        assert not crosses_the_wire(self._site("receive", CLIENT), self._site("send", SERVER))


def test_the_false_edge_from_the_design_is_gone(tmp_path: Path) -> None:
    """The repro: ``handle_event("refresh")`` and ``push_event(socket,
    "refresh")`` in one file gave ``send:refresh → receive:refresh``."""
    from hypergumbo_core.linkers.phoenix_ipc import link_phoenix_ipc

    (tmp_path / "live.ex").write_text(
        'defmodule L do\n'
        '  def handle_event("refresh", _p, socket) do\n'
        '    {:noreply, push_event(socket, "refresh", %{})}\n'
        '  end\n'
        'end\n'
    )
    assert link_phoenix_ipc(tmp_path).edges == []


def test_liveview_round_trip_across_template_server_and_hook(tmp_path: Path) -> None:
    from hypergumbo_core.linkers.phoenix_ipc import link_phoenix_ipc

    (tmp_path / "lib").mkdir()
    (tmp_path / "assets").mkdir()
    (tmp_path / "lib" / "player_live.ex").write_text(
        'defmodule PlayerLive do\n'
        '  def handle_event("play_pause", _p, socket) do\n'
        '    {:noreply, socket |> push_event("play", %{})}\n'
        '  end\n'
        'end\n'
    )
    (tmp_path / "lib" / "player_live.html.heex").write_text(
        '<button phx-click="play_pause">Play</button>\n')
    (tmp_path / "assets" / "app.js").write_text(
        'Hooks.AudioPlayer = { mounted() { this.handleEvent("play", () => {}) } }\n')

    result = link_phoenix_ipc(tmp_path)

    pairs = sorted((e.src.split(":", 1)[0], e.dst.split(":", 1)[0], e.meta["event"])
                   for e in result.edges)
    assert pairs == [("elixir", "javascript", "play"), ("heex", "elixir", "play_pause")]
    langs = {s.discovery_language for s in result.symbols}
    assert langs == {"elixir", "heex", "javascript"}
