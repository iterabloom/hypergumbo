# SPDX-License-Identifier: AGPL-3.0-or-later
"""Dart: a call the shared lookup refuses to bind is an unresolved edge, not dropped (WI-gizon).

Two files declare the same class with the same method, and nothing in the
caller's file says which one it means. The lookup keeps both holders and
chooses neither; before, the registry kept the one registered last and the
call bound to it. Dropping the call would read, to every consumer, as no call.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_common.dart import analyze_dart

_DATABASE = """
class Database {{
  int save(String data) {{
    return {n};
  }}
}}
"""


def test_a_typed_call_two_declarations_answer_is_an_unresolved_edge(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "db.dart").write_text(_DATABASE.format(n=1))
    (tmp_path / "b" / "db.dart").write_text(_DATABASE.format(n=2))
    (tmp_path / "main.dart").write_text("void process(Database db) {\n  db.save('x');\n}\n")
    result = analyze_dart(tmp_path)
    process = [s for s in result.symbols if s.name == "process"]
    assert process, "reach: the caller has a symbol"
    edges = [e for e in result.edges if e.src == process[0].id and e.edge_type == "calls"]
    assert len(edges) == 1
    (edge,) = edges
    assert edge.is_resolved is False
    assert edge.resolved_by is None
    assert "save" in edge.dst


def test_with_one_declaration_imported_the_typed_call_binds(tmp_path: Path) -> None:
    """The type is the one the caller's import names: the shared linker binds
    the call through the file's table. (Before ADR-0064's Dart adapter the
    analyzer bound it by name with no import written; Dart makes no type of
    another file visible without one, and that case is the test above.)"""
    import contextlib
    import io
    import json

    from hypergumbo_core.cli import run_behavior_map

    (tmp_path / "db.dart").write_text(_DATABASE.format(n=1))
    (tmp_path / "main.dart").write_text(
        "import 'db.dart';\n\nvoid process(Database db) {\n  db.save('x');\n}\n")
    out = tmp_path / "map.json"
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        run_behavior_map(tmp_path, out_path=out, progress=False, enable_handler_slices=False,
                         no_sketch_fan_out=True, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    saves = [n["id"] for n in data["nodes"] if n["name"] == "Database.save"]
    edges = [e for e in data["edges"] if e["type"] == "calls" and e["dst"] in saves
             and not (e.get("meta") or {}).get("superseded_by")]
    assert len(edges) == 1 and edges[0]["is_resolved"] is True
    assert edges[0]["meta"]["resolved_by"] == "receiver_type"
