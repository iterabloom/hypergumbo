# SPDX-License-Identifier: AGPL-3.0-or-later
"""Nim and Solidity give the same output with their passes run in forked
workers as in one process: each worker's Pass-1 tables merge in file order
(Nim's type declarations as recording them one after another would). The
forked runs here are in this process, so the merges are measured."""
from __future__ import annotations

from itertools import product
from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_extended1.nim import NimAnalyzer, _NimTypes
from hypergumbo_lang_extended1.solidity import SolidityAnalyzer

FIXTURES: dict[type, dict[str, str]] = {
    NimAnalyzer: {
        "src/shapes.nim": "type\n  Square* = object\n    side*: int\n  Sides* = seq[int]\n"
                          "proc area*(s: Square): int = s.side * s.side\n",
        "src/util.nim": "type Sides* = seq[float]\nproc twice*[T](x: T): T = x + x\n",
        "src/main.nim": "import shapes, util\nlet s = Square(side: 2)\necho area(s)\necho twice(3)\n",
    },
    SolidityAnalyzer: {
        "contracts/Base.sol": "pragma solidity ^0.8.0;\ncontract Base { function f() public virtual {} }\n",
        "contracts/Lib.sol": "pragma solidity ^0.8.0;\nlibrary Lib { function g(uint x) internal pure returns (uint) { return x; } }\n",
        "contracts/Main.sol": "pragma solidity ^0.8.0;\nimport './Base.sol';\nimport './Lib.sol';\n"
                              "contract Main is Base { using Lib for uint;\n"
                              "  function f() public override { uint y = 1; y.g(); super.f(); } }\n",
    },
}


@pytest.mark.parametrize("cls", list(FIXTURES), ids=lambda c: c.__name__)
def test_forked_passes_give_the_serial_output(
    cls: type, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FIXTURES[cls].items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(cls().analyze(tmp_path))
    assert serial["symbols"]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(cls().analyze(tmp_path)) == serial
    assert forked_workers.stats["workers"] >= 4 and forked_workers.stats["failed"] == 0


def test_a_worker_starts_from_empty_state_on_self() -> None:
    nim = NimAnalyzer()
    scope = nim.fresh_pass1_state()
    assert scope is nim._scope and scope.modules == {} and scope.generics == {}
    solidity = SolidityAnalyzer()
    symbols, scopes = solidity.fresh_pass1_state()
    assert symbols is solidity._file_symbols == {} and scopes is solidity._file_scopes == {}


# Each record: an alias text (a str) or a nominal declaration (None).
_RECORDS = ["seq[int]", "seq[float]", None]


@pytest.mark.parametrize("first,second", list(product(
    [(), *[(r,) for r in _RECORDS], *product(_RECORDS, repeat=2)],
    [(), *[(r,) for r in _RECORDS], *product(_RECORDS, repeat=2)],
)))
def test_merged_type_tables_equal_one_table_recording_both(
    first: tuple, second: tuple,
) -> None:
    import tree_sitter_language_pack as pack

    def node(record: "str | None"):  # noqa: ANN202 - a tree-sitter node
        text = f"type T = {record}\n" if record else "type T = object\n"
        source = text.encode()
        root = pack.get_parser("nim").parse(source).root_node
        stack = [root]
        while stack:
            current = stack.pop()
            if current.type in ("type_expression", "object_declaration"):
                return current, source
            stack.extend(current.children)
        raise AssertionError(text)  # pragma: no cover - the grammar gives one

    def recorded(records: tuple) -> _NimTypes:
        table = _NimTypes()
        for record in records:
            rhs, source = node(record)
            table.record("T", rhs, source)
        return table

    whole = recorded(first + second)
    merged = recorded(first)
    merged.merge(recorded(second))
    assert (merged.aliases, merged.nominal, merged._conflicted) == (
        whole.aliases, whole.nominal, whole._conflicted,
    )
