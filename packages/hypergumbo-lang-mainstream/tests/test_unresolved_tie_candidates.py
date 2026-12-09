# SPDX-License-Identifier: AGPL-3.0-or-later
"""A call left unresolved because of a tie lists the tie in the written map.

Through ``run_behavior_map``: the analyzer, every linker, the fold and
finalize, as a survey runs them. The ids in ``meta["candidates"]`` are the
map's own node ids (relative paths), so a reader can follow them.

* Rust: a call inside a macro's arguments is looked up by the analyzer
  itself; ``helper()`` that two modules declare is refused (``refused_tie``)
  and both are stated on the stub.
* TypeScript: nothing types ``x`` in ``x.drain()``; the name linker finds
  two methods of that name, binds neither, and the registry states both.
* C#: the same shape, and no list. The name step does not run for C# (its
  analyzer screens no library names), so no lookup refused anything: an
  absent key says that, and not that no declaration has the name.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map


def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = tmp_path / "repo"
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _stub(data: dict[str, Any], caller: str, callee: str) -> dict[str, Any]:
    nodes = {n["id"]: n for n in data["nodes"]}
    (edge,) = [
        e for e in data["edges"]
        if e["type"] == "calls" and not e.get("is_resolved")
        and nodes[e["src"]]["name"] == caller
        and (e.get("meta") or {}).get("callee_name") == callee
    ]
    return edge


def _named(data: dict[str, Any], ids: list[str]) -> list[tuple[str, str]]:
    nodes = {n["id"]: n for n in data["nodes"]}
    return [(nodes[i]["name"], Path(nodes[i]["path"]).name) for i in ids]


def test_rust_a_name_in_a_macro_that_two_modules_declare(tmp_path: Path) -> None:
    data = _map(tmp_path, {
        "Cargo.toml": '[package]\nname = "demo"\nversion = "0.1.0"\n',
        "src/lib.rs": "pub mod a;\npub mod b;\npub mod user;\n",
        "src/a.rs": "pub fn helper() -> i32 { 1 }\n",
        "src/b.rs": "pub fn helper() -> i32 { 2 }\n",
        "src/user.rs": 'pub fn run() { println!("{}", helper()); }\n',
    })
    stub = _stub(data, "run", "helper")
    assert _named(data, stub["meta"]["candidates"]) == [("helper", "a.rs"), ("helper", "b.rs")]
    assert "candidates_cut" not in stub["meta"]


def test_typescript_an_untyped_receiver_and_two_methods_of_the_name(tmp_path: Path) -> None:
    data = _map(tmp_path, {
        "lib.ts": (
            "export class A { drain() { return 1; } }\n"
            "export class B { drain() { return 2; } }\n"
        ),
        "main.ts": "export function run(x: any) { return x.drain(); }\n",
    })
    stub = _stub(data, "run", "drain")
    assert _named(data, stub["meta"]["candidates"]) == [("A.drain", "lib.ts"), ("B.drain", "lib.ts")]


def test_csharp_no_lookup_refused_so_no_list(tmp_path: Path) -> None:
    data = _map(tmp_path, {
        "Lib.cs": (
            "namespace App {\n"
            "    public class A { public int Drain() { return 1; } }\n"
            "    public class B { public int Drain() { return 2; } }\n"
            "}\n"
        ),
        "Main.cs": (
            "namespace App {\n"
            "    public class Main {\n"
            "        public static int Run(dynamic x) { return x.Drain(); }\n"
            "    }\n"
            "}\n"
        ),
    })
    stub = _stub(data, "Main.Run", "Drain")
    assert "candidates" not in (stub.get("meta") or {})
