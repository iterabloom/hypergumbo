# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/site-slices``: one forward slice per function that holds an allowlisted site.

A two-file package, a map of it written by hand, and a stand-in for
``check-io-allowlist --list``: the script's own work is joining a listed line
to the def around it and writing what that def reaches.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
from pathlib import Path

import pytest

from hypergumbo_core.ir import Edge, Span, Symbol

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SRC = "packages/hypergumbo-demo/src/demo"


def _load():
    loader = importlib.machinery.SourceFileLoader("site_slices", str(SCRIPTS / "site-slices"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("site_slices", loader))
    loader.exec_module(module)
    return module


slices = _load()


def _symbol(name: str, kind: str, file: str, first: int, last: int) -> Symbol:
    path = f"{SRC}/{file}"
    return Symbol(id=f"python:{path}:{first}-{last}:{name}:{kind}", name=name, kind=kind, language="python",
                  path=path, span=Span(start_line=first, end_line=last, start_col=0, end_col=0))


def _edge(src: Symbol, dst: Symbol, line: int) -> Edge:
    return Edge.create(src=src.id, dst=dst.id, edge_type="calls", line=line, confidence=0.9,
                       origin="python", origin_run_id="run-1")


@pytest.fixture()
def repo(tmp_path: Path) -> tuple[Path, Path]:
    """A root with the package, a listing script, and the map of the package."""
    root = tmp_path / "repo"
    (root / SRC).mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / SRC / "fetch.py").write_text("\n" * 30)
    listing = "\n".join([
        "hypergumbo-demo\tdemo.fetch:12\tget\tnetwork\turllib.request.urlopen",
        "hypergumbo-demo\tdemo.fetch:14\tget.inner\tfs_write\t*.write_text",
        "scripts\tscripts/tool:3\tmain\tprocess\tsubprocess.run",
    ])
    (root / "scripts" / "check-io-allowlist").write_text(f"import sys\nsys.stdout.write({listing + chr(10)!r})\n")
    get, inner = _symbol("get", "function", "fetch.py", 10, 16), _symbol("inner", "function", "fetch.py", 13, 15)
    near, far, beyond = (_symbol(n, "function", "fetch.py", a, a + 1) for n, a in (("near", 1), ("far", 4), ("beyond", 7)))
    deep = _symbol("deep", "function", "fetch.py", 20, 21)
    edges = [_edge(get, near, 11), _edge(near, far, 2), _edge(far, beyond, 5), _edge(inner, deep, 14)]
    behaviour_map = {"schema_version": "9.9.9", "nodes": [s.to_dict() for s in (get, inner, near, far, beyond, deep)],
                     "edges": [e.to_dict() for e in edges],
                     "analysis_runs": [{"pass": "scip_python", "nodes_emitted": 6}]}
    map_path = tmp_path / "map.json"
    map_path.write_text(json.dumps(behaviour_map))
    return root, map_path


def test_one_slice_per_outermost_function_two_hops_deep(repo, tmp_path: Path, capsys) -> None:
    root, map_path = repo
    out = tmp_path / "out"
    assert slices.main(["--map", str(map_path), "--out", str(out), "--root", str(root)]) == 0
    assert "1 slices" in capsys.readouterr().out
    assert (out / "index.tsv").read_text() == "demo.fetch\t10\t16\tdemo.fetch__get.slice.json\n"
    data = json.loads((out / "demo.fetch__get.slice.json").read_text())
    assert data["view"] == "slice" and data["schema_version"] == "9.9.9"
    feature = data["feature"]
    names = {n["name"] for n in feature["nodes"]}
    assert names == {"get", "inner", "near", "far", "deep"}, "beyond is three hops away; deep is reached from the nested def"
    assert [i.split(":")[-2] for i in feature["entry_nodes"]] == ["get", "inner"], "the outermost def and the def nested in it"
    assert len(feature["edges"]) == 3 and feature["query"]["hops"] == 2
    assert "hop_limit" in feature["limits_hit"]


def test_the_depth_is_an_option(repo, tmp_path: Path) -> None:
    root, map_path = repo
    out = tmp_path / "out"
    assert slices.main(["--map", str(map_path), "--out", str(out), "--root", str(root), "--hops", "3"]) == 0
    feature = json.loads((out / "demo.fetch__get.slice.json").read_text())["feature"]
    assert "beyond" in {n["name"] for n in feature["nodes"]}


def test_a_site_in_no_function_of_the_map_is_a_map_of_another_tree(repo, tmp_path: Path, capsys) -> None:
    root, map_path = repo
    script = root / "scripts" / "check-io-allowlist"
    script.write_text(script.read_text().replace("demo.fetch:12", "demo.fetch:29"))
    assert slices.main(["--map", str(map_path), "--out", str(tmp_path / "out"), "--root", str(root)]) == 2
    assert "no function of the map contains demo.fetch:29" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_a_map_the_scip_python_pass_did_not_type_is_refused(repo, tmp_path: Path, capsys) -> None:
    root, map_path = repo
    plain = json.loads(map_path.read_text())
    plain["analysis_runs"] = [{"pass": "python", "nodes_emitted": 6}]
    map_path.write_text(json.dumps(plain))
    out = tmp_path / "out"
    assert slices.main(["--map", str(map_path), "--out", str(out), "--root", str(root)]) == 1
    assert "the map is not typed (scip_python has no analysis_runs record" in capsys.readouterr().err
    assert not out.exists()
    assert slices.main(["--map", str(map_path), "--out", str(out), "--root", str(root), "--allow-untyped"]) == 0
    assert (out / "demo.fetch__get.slice.json").is_file()


def test_a_sites_file_is_read_in_place_of_running_the_scan(repo, tmp_path: Path) -> None:
    root, map_path = repo
    (root / "scripts" / "check-io-allowlist").write_text("raise SystemExit('the scan ran')\n")
    sites = tmp_path / "sites.tsv"
    sites.write_text("hypergumbo-demo\tdemo.fetch:14\tget.inner\tfs_write\t*.write_text\n")
    out = tmp_path / "out"
    assert slices.main(["--map", str(map_path), "--out", str(out), "--root", str(root), "--sites", str(sites)]) == 0
    assert (out / "index.tsv").read_text() == "demo.fetch\t10\t16\tdemo.fetch__get.slice.json\n"
    sites.write_text("hypergumbo-demo\tdemo.fetch:29\tget\tnetwork\turllib.request.urlopen\n")
    assert slices.main(["--map", str(map_path), "--out", str(out), "--root", str(root), "--sites", str(sites)]) == 2


def test_a_package_module_is_found_as_its_init_file(tmp_path: Path) -> None:
    root = tmp_path / "r"
    (root / "packages/p/src/pkg/sub").mkdir(parents=True)
    (root / "packages/p/src/pkg/sub/__init__.py").write_text("")
    (root / "packages/p/src/pkg/mod.py").write_text("")
    assert slices.source_path(root, "p", "pkg.sub") == "packages/p/src/pkg/sub/__init__.py"
    assert slices.source_path(root, "p", "pkg.mod") == "packages/p/src/pkg/mod.py"
