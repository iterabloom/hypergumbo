# SPDX-License-Identifier: AGPL-3.0-or-later
"""A slice crosses a Phoenix channel, from ``broadcast!`` to ``handle_in``.

``def handle_in("order", ...)`` is the handler of the event it names, so the
receive stand-in minted on that line states ``receive_form="declared"`` and the
enclosure pass gives it a ``dispatches_to`` edge to the function. Surveyed by
the real Elixir analyzer; the slice is the ``slice`` command's.
"""
from __future__ import annotations

import json
from pathlib import Path

FILES = {
    "mix.exs": (
        "defmodule App.MixProject do\n"
        "  use Mix.Project\n"
        "  defp deps do\n"
        '    [{:phoenix, "~> 1.7"}]\n'
        "  end\n"
        "end\n"
    ),
    "notify.ex": (
        "defmodule App.Notify do\n"
        "  def notify(socket) do\n"
        '    broadcast!(socket, "order", %{})\n'
        "  end\n"
        "end\n"
    ),
    "channel.ex": (
        "defmodule App.OrderChannel do\n"
        "  use Phoenix.Channel\n"
        "  def process(p), do: IO.puts(p)\n"
        '  def handle_in("order", payload, socket) do\n'
        "    process(payload)\n"
        "    {:noreply, socket}\n"
        "  end\n"
        "end\n"
    ),
}


def test_a_broadcast_reaches_the_handler_and_back(tmp_path: Path) -> None:
    from hypergumbo_core.cli import main, run_behavior_map

    root = tmp_path / "app"
    root.mkdir()
    for name, text in FILES.items():
        (root / name).write_text(text)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=root, out_path=out, include_sketch_precomputed=False)
    names = {n["id"]: n["name"].split(".")[-1] for n in json.loads(out.read_text())["nodes"]}

    def reached(entry: str, *flags: str) -> set[str]:
        node = next(i for i, name in names.items() if name == entry)
        sliced = tmp_path / "slice.json"
        assert main([
            "slice", str(root), "--input", str(out), "--entry", node,
            "--out", str(sliced), *flags,
        ]) == 0
        return {names[i] for i in json.loads(sliced.read_text())["feature"]["node_ids"]}

    assert {"handle_in", "process"} <= reached("notify")
    assert {"handle_in", "notify"} <= reached("process", "--reverse")
