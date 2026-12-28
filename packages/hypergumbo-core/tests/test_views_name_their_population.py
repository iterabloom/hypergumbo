# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/commands/symbols.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/sketch.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/compact.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/metrics.py
"""Each view says which population it ranks or counts (WI-kojof).

"Which symbols matter" is answered over three populations: ``symbols`` ranks
every node of the map a kind does not hide, external stand-ins included; the
sketch's Key Symbols ranks key declarations outside tests and generated files;
compact projects any kind and counts its own selection under the names the
survey uses for the whole repository. Each output now says which, in counts
read off the run (so the statement cannot drift from the filter), and a
compact node keeps ``discovery_language``, the only place a route or stand-in
node names its language.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import cmd_symbols
from hypergumbo_core.compact import compact_node
from hypergumbo_core.ir import Span, Symbol
from hypergumbo_core.metrics import compute_metrics, view_metrics
from hypergumbo_core.schema import SCHEMA_VERSION
from hypergumbo_core.sketch import _format_symbols

_ANSI_SGR = re.compile(r"\x1b\[[0-9;]*m")
_SPAN = {"start_line": 1, "end_line": 2, "start_col": 0, "end_col": 1}


def _node(node_id: str, name: str, kind: str, **extra: Any) -> dict[str, Any]:
    return {"id": node_id, "name": name, "kind": kind, "language": "python",
            "path": "src/a.py", "span": _SPAN, **extra}


class _Args:
    path: str
    input: str | None = None
    kind: str | None = None
    language: str | None = None
    limit = 200
    all = False
    exclude_tests = False
    max_per_file: int | None = None


def _symbols_output(tmp_path: Path, capsys: Any, **options: Any) -> str:
    main = "python:src/a.py:1-2:main:function"
    helper = "python:src/a.py:3-4:helper:function"
    external = "python:requests:0-0:get:function"
    behavior_map = {
        "schema_version": SCHEMA_VERSION,
        "nodes": [
            _node(main, "main", "function"),
            _node(helper, "helper", "function"),
            _node("python:src/a.py:1-9:file:file", "a.py", "file"),
            _node(external, "get", "function", path="", meta={"external_boundary": True}),
        ],
        "edges": [
            {"id": "edge:1", "src": main, "dst": helper, "type": "calls",
             "line": 1, "confidence": 0.9},
            {"id": "edge:2", "src": main, "dst": external, "type": "calls",
             "line": 2, "confidence": 0.9},
        ],
    }
    (tmp_path / "hypergumbo.results.json").write_text(json.dumps(behavior_map))
    args = _Args()
    args.path = str(tmp_path)
    for key, value in options.items():
        setattr(args, key, value)
    assert cmd_symbols(args) == 0  # type: ignore[arg-type]
    return _ANSI_SGR.sub("", capsys.readouterr().out)


def test_symbols_says_what_it_ranked(tmp_path: Path, capsys: Any) -> None:
    out = _symbols_output(tmp_path, capsys)
    assert re.search(
        r"Ranked 3 of the map's 4 nodes, 1 of them external stand-ins; 1 hidden by\s+kind",
        out,
    ), out
    assert "0 left out by the options given" in out


def test_an_empty_result_still_says_what_was_left_out(tmp_path: Path, capsys: Any) -> None:
    """"No symbols found" is read against the population: here ``--language``
    left every node out, and the line says so."""
    out = _symbols_output(tmp_path, capsys, language="go")
    assert "No symbols found." in out
    assert re.search(
        r"Ranked 0 of the map's 4 nodes, 0 of them external stand-ins; 1 hidden by\s+kind",
        out,
    ), out
    assert "3 left out by the options given" in out


def test_symbols_options_narrowing_is_counted(tmp_path: Path, capsys: Any) -> None:
    out = _symbols_output(tmp_path, capsys, max_per_file=1)
    assert re.search(r"Ranked 2 of the map's 4 nodes", out), out
    assert "1 left out by the options given" in out


def _symbol(name: str, kind: str, path: str) -> Symbol:
    return Symbol(
        id=f"python:{path}:1-2:{name}:{kind}", name=name, kind=kind,
        language="python", path=path, span=Span(1, 2, 0, 1), origin="test",
        origin_run_id="uuid:test",
    )


def test_key_symbols_says_what_it_ranked_among(tmp_path: Path) -> None:
    symbols = [
        _symbol("run", "function", "src/app.py"),
        _symbol("App", "class", "src/app.py"),
        _symbol("test_run", "function", "tests/test_app.py"),
        _symbol("app.py", "file", "src/app.py"),
    ]
    section = _format_symbols(symbols, [], tmp_path)
    assert (
        "*Ranked among 2 of the map's 4 symbols: declarations of a key kind, "
        "outside test code and generated files. ★ = centrality ≥ 50% of max*"
    ) in section


def test_a_compact_node_keeps_discovery_language() -> None:
    route = Symbol(
        id="python:src/app.py:3-3:GET /x:route", name="GET /x", kind="route",
        language=None, discovery_language="python", path="src/app.py",
        span=Span(3, 3, 0, 1), origin="test", origin_run_id="uuid:test",
    )
    assert compact_node(route)["discovery_language"] == "python"


def test_a_compact_node_omits_a_null_discovery_language() -> None:
    """Control: a node that names its language in ``language`` carries no
    ``discovery_language`` key, as every null optional field is omitted."""
    assert "discovery_language" not in compact_node(_symbol("run", "function", "src/app.py"))


def test_a_view_s_metrics_say_they_count_the_view() -> None:
    full = compute_metrics([], [])
    assert "scope" not in full
    assert view_metrics([], [], full)["scope"] == "view"
