# SPDX-License-Identifier: AGPL-3.0-or-later
"""A type-checker backend that does not exist, added by writing its description and nothing else.

``type_backends`` promises that one entry in ``TYPE_BACKENDS`` is all core
needs. Here an invented tool, ``scip-made``, gets an entry and a package of a
few lines, in a process of its own because core reads the table while it loads.
It reads Go, whose built-in analyzer already says how a second analyzer's records
pair with its own; a language that has only had one needs that line too.
Then the real command surveys a repository with it, and everything a person can
ask of a backend is asked of this one. No list in core is edited.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/type_backends.py
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import hypergumbo_core
from hypergumbo_core.type_backends import TYPE_BACKENDS

#: Runs before anything else of core is imported, as the entry in the table would be.
DESCRIPTION = '''
from hypergumbo_core import type_backends as t

RUNS = {runs}
t.TYPE_BACKENDS += (t.TypeBackend(
    program="scip-made", reads="Go", languages=("go",), beside=("go",),
    missing=lambda repo_root: None, steps=lambda: "Download scip-made by hand.",
    install=lambda say: say("installing scip-made"), download_mb=(7, 11), gives_sites=True,
    runs_code=t.RunsCode(
        found=lambda root: "a made build" if (root / "made.txt").exists() else None,
        target="the Go here", runs="made.txt as you.", briefly="made.txt", revoking=("made.txt",),
        only_where_found=True) if RUNS else None),)
'''

#: The package: how to get the index, how to read it.
PACKAGE = '''
import hypergumbo_core.analyze.registry as r
from hypergumbo_core.backend_runner import BackendArm, run_backend
from hypergumbo_core.ir import Span, Symbol
from hypergumbo_core.type_backends import type_backend

MADE = type_backend("scip_made")

def translate(scip_bytes, repo_root, *, run_id, log, sites):
    name = scip_bytes.decode()
    return [Symbol(id=f"go:a.go:1-1:{name}:function", name=name, kind="function", language="go",
                   path="a.go", span=Span(1, 1, 0, 1), origin="scip", origin_run_id=run_id)], []

ARM = BackendArm(name=MADE.name, index=lambda root, scratch, log: b"only_the_indexer_knows",
                 translate=translate, has_sources=lambda root: True)

@r.register_analyzer("scip_made", priority=45, languages=["go"], backend="scip", emits_origin="scip",
                     executes_analysed_code=MADE.runs_code is not None,
                     merge=r.MergeAnchor(name_key=r.as_emitted, span_role=r.SPAN_ROLE_TOKEN, observes=()))
def analyze(repo_root):
    return run_backend(ARM, repo_root)
'''


def _program(runs: bool, body: str) -> str:
    return DESCRIPTION.format(runs=runs) + textwrap.dedent(body)


def _start(tmp_path: Path, program: str, *arguments: str) -> "subprocess.CompletedProcess[str]":
    (tmp_path / "hypergumbo_lang_scip_made").mkdir(exist_ok=True)
    (tmp_path / "hypergumbo_lang_scip_made" / "__init__.py").write_text(PACKAGE)
    env = {name: value for name, value in os.environ.items() if not name.startswith("HYPERGUMBO_")}
    env.update({
        "PYTHONPATH": os.pathsep.join([str(tmp_path), *filter(None, sys.path)]),
        "HYPERGUMBO_MIN_MEMORY_MB": "0", "HYPERGUMBO_SCIP_GO": "0", "HYPERGUMBO_NO_CACHE": "1",
        **{f"XDG_{kind}_HOME": str(tmp_path / kind) for kind in ("CACHE", "CONFIG", "DATA", "STATE")},
    })
    return subprocess.run([sys.executable, "-c", program, *arguments], env=env, cwd=tmp_path,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)


#: The package registers through an entry point; an invented one has none, so it is imported.
COMMAND = '''
    import sys
    from hypergumbo_core.analyze import registry
    registry.ensure_discovered()
    import hypergumbo_lang_scip_made
    from hypergumbo_core.cli import main
    sys.exit(main(sys.argv[1:]))
'''


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "a.go").write_text("package a\n\nfunc plain() {}\n")
    return tmp_path / "repo"


def _names(tmp_path: Path, repo: Path, *options: str, runs: bool = False) -> set:
    out = tmp_path / "map.json"
    done = _start(tmp_path, _program(runs, COMMAND), *options, "survey", str(repo), "--out", str(out))
    assert done.returncode == 0, done.stderr
    return {node["name"] for node in json.loads(out.read_text())["nodes"]}


def test_a_survey_uses_it_until_it_is_turned_off(tmp_path: Path, repo: Path) -> None:
    assert {"plain", "only_the_indexer_knows"} <= _names(tmp_path, repo)
    off = _names(tmp_path, repo, "--backend", "tree-sitter")
    assert "plain" in off and "only_the_indexer_knows" not in off


def test_one_that_would_run_the_repository_s_code_asks_first(tmp_path: Path, repo: Path) -> None:
    """It may run code only where a ``made.txt`` is: elsewhere there is nothing to ask."""
    assert "only_the_indexer_knows" in _names(tmp_path, repo, runs=True)
    (repo / "made.txt").write_text("x\n")
    asked = _start(tmp_path, _program(True, COMMAND), "survey", str(repo), "--out", str(tmp_path / "no.json"))
    assert asked.returncode == 2 and not (tmp_path / "no.json").exists()
    assert "a made build" in asked.stderr and "--backend scip-made" in asked.stderr
    granted = _start(tmp_path, _program(True, COMMAND), "trust-backend", "scip_made", str(repo))
    assert granted.returncode == 0, granted.stderr
    assert "only_the_indexer_knows" in _names(tmp_path, repo, runs=True)
    (repo / "made.txt").write_text("changed\n")
    again = _start(tmp_path, _program(True, COMMAND), "survey", str(repo), "--out", str(tmp_path / "no.json"))
    assert again.returncode == 2, "a changed file takes the yes back"


def test_every_list_in_core_has_it(tmp_path: Path) -> None:
    done = _start(tmp_path, _program(False, '''
        import json
        from pathlib import Path
        from hypergumbo_core import backend_install, backend_selection, memory_forecast, supplied_index
        from hypergumbo_core.analyze.registry import ensure_discovered
        from hypergumbo_core.cli import _extras_components, build_parser
        from hypergumbo_core.linkers.registry import get_all_linkers
        from hypergumbo_core.type_backends import producers_of
        ensure_discovered()
        needs = {one.name: sum(one.depends_on or [], []) for one in get_all_linkers()}
        print(json.dumps({
            "flag": build_parser().parse_args(["--backend", "scip-made", "cache-status"]).backend,
            "install": build_parser().parse_args(["install-backend", "scip-made"]).backends,
            "size": backend_install.SIZES_MB["scip-made"],
            "extras": "scip-made" in [row[0] for row in _extras_components()],
            "cache key": "scip_made" in backend_selection.resolved_backend_set(
                repo_root=Path("."), environ={}, has_program=lambda name: name == "scip_made"),
            "supplied": supplied_index.PRODUCERS["scip-made"],
            "producers": producers_of("go"),
            "memory": "scip_made" in memory_forecast.TYPE_CHECKERS,
            "sites": "scip_made" in needs["site-resolution-linker"],
        }))
        '''))
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {
        "flag": "scip-made", "install": ["scip-made"], "size": [7, 11], "extras": True, "cache key": True,
        "supplied": "scip_made", "producers": ["go", "scip_go", "scip_made"], "memory": True, "sites": True,
    }


def _backends_listed(tree: ast.AST) -> "list[tuple[int, list[str]]]":
    """Each literal list, tuple, set or dict that names two backends or more."""
    spelled = {word: one.name for one in TYPE_BACKENDS for word in (one.name, one.program, one.variable)}
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            items = [*node.keys, *node.values]
        elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
            items = list(node.elts)
        else:
            continue
        named = {spelled[item.value] for item in items
                 if isinstance(item, ast.Constant) and isinstance(item.value, str) and item.value in spelled}
        if len(named) > 1:
            found.append((node.lineno, sorted(named)))
    return found


def test_no_module_of_core_keeps_a_list_of_its_own() -> None:
    """Two backends named side by side are a list, and the next backend is missing from it."""
    source = Path(hypergumbo_core.__file__).parent
    kept = {str(path.relative_to(source)): listed for path in source.rglob("*.py")
            if (listed := _backends_listed(ast.parse(path.read_text(encoding="utf-8"))))}
    assert kept == {}
    assert _backends_listed(ast.parse('X = {"scip_go": 1, "scip-java": 2}')) == [(1, ["scip_go", "scip_java"])]
