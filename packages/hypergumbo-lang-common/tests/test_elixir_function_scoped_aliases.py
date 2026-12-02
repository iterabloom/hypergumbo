# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/elixir.py
"""An ``alias`` written inside a function binds its name in that function.

Elixir scopes ``alias`` lexically. The analyzer kept one alias table per file,
filled in walk order, so two functions that each wrote ``alias X, as: Enc``
for two modules shared whichever came last: ``Enc.encode`` under
``alias Jason, as: Enc`` was named ``Poison.encode``.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_common.elixir import _alias_hints_under, analyze_elixir

_SOURCE = """\
defmodule M do
  alias Plug.Conn
  def context() do
    alias Jason, as: Enc
    Enc.encode(%{})
  end
  def field() do
    alias Poison, as: Enc
    Enc.encode(%{})
  end
  def mixed() do
    alias Ecto.Changeset, as: Only
    Conn.send_resp(nil, 200, "")
    Only.change(%{})
  end
end
"""


def _calls(tmp_path: Path) -> dict[tuple[str, int], str]:
    (tmp_path / "m.ex").write_text(_SOURCE)
    result = analyze_elixir(tmp_path)
    return {
        (e.src.split(":")[-2], e.line): e.dst
        for e in result.edges if e.edge_type == "calls"
    }


def test_each_function_sees_its_own_alias(tmp_path: Path) -> None:
    calls = _calls(tmp_path)
    assert calls[("M.context", 5)].startswith("elixir:Jason:"), calls
    assert calls[("M.field", 9)].startswith("elixir:Poison:"), calls


def test_module_and_unambiguous_function_aliases_still_name_their_module(tmp_path: Path) -> None:
    """Control: a module-level alias, and a function's alias whose name means
    one thing in the file, name their module as before."""
    calls = _calls(tmp_path)
    assert calls[("M.mixed", 13)].startswith("elixir:Plug.Conn:"), calls
    assert calls[("M.mixed", 14)].startswith("elixir:Ecto.Changeset:"), calls


def test_the_file_table_leaves_out_a_name_two_functions_disagree_on() -> None:
    from tree_sitter_language_pack import get_parser

    source = _SOURCE.encode()
    tree = get_parser("elixir").parse(source)
    hints = _alias_hints_under(tree.root_node, source)
    assert "Enc" not in hints, hints
    assert hints.get("Only") == "Ecto.Changeset", hints
    assert hints.get("Conn") == "Plug.Conn", hints
