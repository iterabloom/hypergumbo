# SPDX-License-Identifier: AGPL-3.0-or-later
"""Groovy and Perl give the same output with their passes run in forked
workers as in one process: Perl's export lists and file packages merge in
file order, and each file's import table comes back as its Pass-2 effect.
The forked runs here are in this process, so the merges are measured."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.ir import AnalysisRun
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.groovy import GroovyAnalyzer
from hypergumbo_lang_mainstream.perl import _ADOPT_RUN, PerlAnalyzer

FIXTURES: dict[type, dict[str, str]] = {
    GroovyAnalyzer: {
        "src/shop/Item.groovy": "package shop\nclass Item { String name; int price() { 1 } }\n",
        "src/shop/Cart.groovy": "package shop\nimport shop.Item\n"
                                "class Cart { int total(Item i) { i.price() } }\n",
        "build.gradle": "plugins { id 'groovy' }\n",
    },
    PerlAnalyzer: {
        "lib/Util.pm": "package Util;\nuse Exporter 'import';\nour @EXPORT = qw(twice);\n"
                       "sub twice { return 2 * shift }\n1;\n",
        "lib/Other.pm": "package Util;\nour @EXPORT = qw(half);\nsub half { return shift / 2 }\n1;\n",
        "bin/run.pl": "use lib 'lib';\nuse Util;\nprint twice(2);\n",
        "t/util.t": "use Util;\ntwice(1);\n",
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
    assert len(serial["import_scopes"]) == len(FIXTURES[cls])
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(cls().analyze(tmp_path)) == serial
    assert forked_workers.stats["workers"] >= 4 and forked_workers.stats["failed"] == 0


def test_perl_tables_belong_to_one_run(tmp_path: Path) -> None:
    """A worker's empty tables are adopted by its first file's run; outside
    ``analyze``, a file of another run starts the tables again."""
    import tree_sitter_language_pack as pack

    source = b"package Util;\nour @EXPORT = qw(twice);\nsub twice { 2 }\n1;\n"
    tree = pack.get_parser("perl").parse(source)
    analyzer = PerlAnalyzer()
    exports, packages = analyzer.fresh_pass1_state()
    assert analyzer._run_id == _ADOPT_RUN and exports is analyzer._exports
    first = AnalysisRun.create(pass_id="perl", version="0")
    analyzer.extract_symbols_from_file(tree, source, tmp_path / "a.pm", "a.pm", first)
    assert analyzer._run_id == first.execution_id and list(exports["Util"]) == ["a.pm"]
    second = AnalysisRun.create(pass_id="perl", version="0")
    analyzer.extract_symbols_from_file(tree, source, tmp_path / "b.pm", "b.pm", second)
    assert analyzer._exports is not exports and list(analyzer._exports["Util"]) == ["b.pm"]
