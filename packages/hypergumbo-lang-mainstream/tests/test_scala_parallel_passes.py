# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Scala analyzer gives the same output with its passes run in forked
workers as in one process: each worker's Pass-1 tables merge in file order
(an element type or a type context keeps its first writer), the registries
are qualified once before Pass 2 in this process, and each file's import
table comes back as its Pass-2 effect."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.scala import ScalaAnalyzer

FILES = {
    "src/main/scala/shop/Item.scala": (
        "package shop\n"
        "case class Item(name: String, price: Int)\n"
        "class Cart { def items: List[Item] = Nil; def first: Item = items.head }\n"
    ),
    "src/main/scala/shop/Store.scala": (
        "package shop\nimport shop.util.Fmt\n"
        "object Store {\n"
        "  def cart: Cart = new Cart\n"
        "  def show(): String = cart.items.map(i => Fmt.price(i.price)).mkString\n"
        "  def top(): String = cart.first.name\n"
        "}\n"
    ),
    "src/main/scala/shop/util/Fmt.scala": (
        "package shop.util\nobject Fmt { def price(p: Int): String = p.toString }\n"
    ),
    "src/main/scala/shop/other/Item.scala": (
        "package shop.other\ncase class Item(label: String)\n"
        "class Cart { def items: List[Item] = Nil }\n"
    ),
}


def test_forked_passes_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(ScalaAnalyzer().analyze(tmp_path))
    assert len(serial["import_scopes"]) == len(FILES)
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(ScalaAnalyzer().analyze(tmp_path)) == serial
    assert forked_workers.stats["workers"] >= 4 and forked_workers.stats["failed"] == 0


def test_pass1_state_merges_keeping_first_writers() -> None:
    analyzer = ScalaAnalyzer()
    first = analyzer.fresh_pass1_state()
    first.element_types["Cart.items"] = "shop.Item"
    first.type_contexts[("elements", "Cart.items")] = "first"  # type: ignore[assignment]
    first.callables["id1"] = "c1"  # type: ignore[assignment]
    run_tables = analyzer.fresh_pass1_state()
    analyzer.merge_pass1_state(first)
    second = first._replace(
        element_types={"Cart.items": "shop.other.Item", "Bag.items": "Int"},
        type_contexts={("elements", "Cart.items"): "second"},  # type: ignore[dict-item]
        callables={"id2": "c2"},  # type: ignore[dict-item]
        file_packages={},
    )
    analyzer.merge_pass1_state(second)
    assert run_tables.element_types == {"Cart.items": "shop.Item", "Bag.items": "Int"}
    assert run_tables.type_contexts == {("elements", "Cart.items"): "first"}
    assert list(run_tables.callables) == ["id1", "id2"]


def test_a_file_whose_import_table_is_missing_leaves_none() -> None:
    analyzer = ScalaAnalyzer()
    analyzer._import_scopes = {}
    analyzer.merge_file_effects((), ("a.scala", None))
    assert analyzer._import_scopes == {}
