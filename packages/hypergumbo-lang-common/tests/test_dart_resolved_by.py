# SPDX-License-Identifier: AGPL-3.0-or-later
"""``resolved_by`` on Dart's call-family edges (audit 0030, WI-hirol; ADR-0064).

One fixture per route the analyzer binds itself: a bare call to a method of
the caller's own class is ``own_type``; to a top-level function of the
caller's library ``same_module``; a ``new`` of a class an import names
``import``. A method on a typed parameter is not bound by the analyzer: it is
reported with the type as written (``receiver_type_hint``), and the shared
linker binds it through the file's table (``test_dart_call_facts.py``). The
inheritance edges (``_heritage_edges``, edge type from the clause) are never
call-family and carry no mark.
"""
from pathlib import Path

from hypergumbo_lang_common.dart import analyze_dart


def _edge(result, src: str, dst: str, edge_type: str = "calls"):
    found = [
        e for e in result.edges
        if e.edge_type == edge_type and f":{src}:" in e.src and f":{dst}:" in e.dst
    ]
    assert len(found) == 1, f"{edge_type} {src} -> {dst}: {len(found)} edge(s)"
    return found[0]


def test_dart_routes(tmp_path: Path) -> None:
    (tmp_path / "db.dart").write_text("class Database {\n  void save(String x) {}\n}\n")
    (tmp_path / "main.dart").write_text(
        "import 'db.dart';\n\n"
        "void helper() {}\n\n"
        "class Runner extends Database {\n"
        "  void tick() {}\n"
        "  void go(Database db) {\n"
        "    db.save('x');\n"
        "    tick();\n"
        "    helper();\n"
        "    var d = new Database();\n"
        "  }\n"
        "}\n"
    )
    result = analyze_dart(tmp_path)
    saved = _edge(result, "Runner.go", "save")
    assert saved.is_resolved is False and saved.resolved_by is None
    assert saved.meta["receiver_type_hint"] == "Database"
    assert _edge(result, "Runner.go", "Runner.tick").resolved_by == "own_type"
    assert _edge(result, "Runner.go", "helper").resolved_by == "same_module"
    made = _edge(result, "Runner.go", "Database", edge_type="instantiates")
    assert made.resolved_by == "import"
    extends = [e for e in result.edges if e.edge_type == "extends"]
    assert extends
    assert all(e.resolved_by is None for e in extends)
