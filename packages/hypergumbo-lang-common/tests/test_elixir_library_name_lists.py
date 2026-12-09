# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/elixir.py
"""The Elixir analyzer's library-name lists hold what the reference documents.

Each list was compared with the Elixir v1.20.5 documentation
(elixir.hexdocs.pm: the pages ``Kernel``, ``Kernel.SpecialForms``, ``Enum``,
``String``, ``GenServer``) for WI-dolut. Each test below runs the analyzer on
source text and checks what one list GIVES a call of a newly listed name,
beside a control that a repository function of an ordinary name is untouched:

* ``_ELIXIR_KERNEL_AUTO_IMPORTS`` (``then``, ``tap``, ``make_ref``, the
  sigil functions, ...): a bare call the enclosing module does not define
  makes no stub, unless an ``import ..., only:`` list names it;
* ``_ELIXIR_LANGUAGE_FORMS`` (``destructure``, ``var!``, ``alias!``): no stub;
* ``_ELIXIR_IMPORTABLE_BARE_FUNCTIONS``: ``join`` is ``Enum``'s (``Enum.join``;
  the ``String`` page has no ``join``), so ``import Enum`` puts ``Enum`` in the
  stub's id and ``import String`` does not;
* ``BEHAVIOUR_CALLBACKS``: ``use GenServer`` roots ``format_status``.
"""
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_common.elixir import analyze_elixir

#: The Kernel page's functions and macros the list lacked, each with a call
#: of an arity the page documents.
_KERNEL_CALLS = {
    "then": "then(x, & &1)",
    "tap": "tap(x, & &1)",
    "make_ref": "make_ref()",
    "binary_part": "binary_part(x, 0, 1)",
    "binary_slice": "binary_slice(x, 0..1)",
    "to_timeout": "to_timeout(hour: 1)",
    "is_non_struct_map": "is_non_struct_map(x)",
    "sigil_C": "sigil_C(x, [])",
    "sigil_c": "sigil_c(x, [])",
    "sigil_D": "sigil_D(x, [])",
    "sigil_N": "sigil_N(x, [])",
    "sigil_r": "sigil_r(x, [])",
    "sigil_S": "sigil_S(x, [])",
    "sigil_s": "sigil_s(x, [])",
    "sigil_T": "sigil_T(x, [])",
    "sigil_U": "sigil_U(x, [])",
    "sigil_W": "sigil_W(x, [])",
    "sigil_w": "sigil_w(x, [])",
}

#: The Kernel macros that call no function, with documented arities.
_FORM_CALLS = {
    "destructure": "destructure([a, b], x)",
    "var!": "var!(x)",
    "alias!": "alias!(x)",
}


def _analyze(root: Path, files: dict[str, str]):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return analyze_elixir(root)


def _stubs(result, caller: str) -> dict[str, str]:
    """name -> stub id of each unresolved call of ``caller``."""
    src = next(s.id for s in result.symbols if s.name == caller)
    return {
        e.dst.split(":")[-2]: e.dst
        for e in result.edges
        if e.edge_type == "calls" and e.src == src and not e.is_resolved
    }


def _body(calls: dict[str, str]) -> str:
    lines = "\n".join(f"    {text}" for text in calls.values())
    return f"defmodule Kern do\n  def run(x) do\n{lines}\n    helper(x)\n  end\nend\n"


def test_a_documented_kernel_name_makes_no_stub(tmp_path: Path) -> None:
    stubs = _stubs(_analyze(tmp_path, {"lib/kern.ex": _body(_KERNEL_CALLS)}), "Kern.run")
    # Reach: the control call in the same body is a stub, so calls are read.
    assert stubs["helper"] == "elixir:external:0-0:helper:unresolved"
    assert not set(_KERNEL_CALLS) & set(stubs), sorted(set(_KERNEL_CALLS) & set(stubs))


def test_a_documented_kernel_macro_that_calls_nothing_makes_no_stub(tmp_path: Path) -> None:
    stubs = _stubs(_analyze(tmp_path, {"lib/kern.ex": _body(_FORM_CALLS)}), "Kern.run")
    assert stubs["helper"] == "elixir:external:0-0:helper:unresolved"
    assert not set(_FORM_CALLS) & set(stubs), sorted(set(_FORM_CALLS) & set(stubs))


def test_a_module_that_defines_a_kernel_name_still_calls_its_own(tmp_path: Path) -> None:
    """Control: the list gates only the call the enclosing module does not
    define; ``Own.then/2`` is ``Own``'s, ``same_module``."""
    result = _analyze(tmp_path, {
        "lib/own.ex": "defmodule Own do\n  def run(x), do: then(x, 1)\n"
                      "  def then(x, y), do: {x, y}\nend\n",
    })
    by_id = {s.id: s for s in result.symbols}
    src = next(s.id for s in result.symbols if s.name == "Own.run")
    calls = [e for e in result.edges if e.edge_type == "calls" and e.src == src]
    assert [(by_id[e.dst].name, e.resolved_by) for e in calls] == [("Own.then", "same_module")]


def test_an_only_list_naming_a_kernel_name_keeps_the_call(tmp_path: Path) -> None:
    """``import Lib, only: [then: 2]`` names the module: the stub stays, with
    ``Lib`` in its id, and the whole pipeline binds it to ``Lib.then``."""
    files = {
        "lib/lib.ex": "defmodule Lib do\n  def then(x, y), do: {x, y}\nend\n",
        "lib/user.ex": "defmodule User do\n  import Lib, only: [then: 2]\n"
                       "  def run(x), do: then(x, 1)\nend\n",
    }
    assert _stubs(_analyze(tmp_path / "a", files), "User.run") == {
        "then": "elixir:Lib:0-0:then:unresolved",
    }
    repo = tmp_path / "repo"
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    out = tmp_path / "out.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    names = {n["id"]: n["name"] for n in data["nodes"]}
    bound = {
        (names[e["src"]], names[e["dst"]], (e.get("meta") or {}).get("resolved_by"))
        for e in data["edges"]
        if e["type"] == "calls" and e.get("is_resolved") and e["src"] in names
    }
    assert ("User.run", "Lib.then", "import") in bound


def test_join_is_enums(tmp_path: Path) -> None:
    """``Enum.join/1|2`` (Enum page); the String page has no ``join``. Each
    module in its own file, so that one file's imports do not serve the
    other's call."""
    result = _analyze(tmp_path, {
        "lib/e.ex": "defmodule JoinsEnum do\n  import Enum\n  def run(xs), do: join(xs)\nend\n",
        "lib/s.ex": "defmodule JoinsString do\n  import String\n"
                    "  def run(xs), do: join(xs)\n  def cut(x), do: split(x)\nend\n",
    })
    assert _stubs(result, "JoinsEnum.run") == {"join": "elixir:Enum:0-0:join:unresolved"}
    assert _stubs(result, "JoinsString.run") == {"join": "elixir:external:0-0:join:unresolved"}
    # Control: a String name under ``import String`` keeps String.
    assert _stubs(result, "JoinsString.cut") == {"split": "elixir:String:0-0:split:unresolved"}


def test_use_genserver_roots_format_status(tmp_path: Path) -> None:
    """``format_status/1`` is a GenServer callback (GenServer page; the
    typespecs page names it as the standard library's optional callback)."""
    result = _analyze(tmp_path, {
        "lib/counter.ex": "defmodule Counter do\n  use GenServer\n"
                          "  def init(x), do: {:ok, x}\n"
                          "  def format_status(status), do: status\n"
                          "  def plain(x), do: x\nend\n",
    })
    by_id = {s.id: s for s in result.symbols}
    rooted = {
        by_id[e.dst].name for e in result.edges
        if e.edge_type == "dispatches_to" and (e.meta or {}).get("mechanism") == "callback"
    }
    # Reach: ``init`` was rooted before; the control ``plain`` is not a callback.
    assert rooted == {"Counter.init", "Counter.format_status"}
