# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the Track A graph updater (ADR-0068): which files are redone,
when the updater refuses, and how a re-analysed subset is merged into the
stored graph. The proof that a merge answers like a full run is the oracle's
L2 level; the last tests here run it on the field report's six-step edit
sequence with real surveys."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hypergumbo_core import incremental as inc
from hypergumbo_core.incremental_oracle import compare_answers, compare_graphs


def _write(root: Path, files: dict[str, str | None]) -> None:
    for rel, text in files.items():
        path = root / rel
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


# --- import scan and resolution -------------------------------------------


def test_module_names_cover_every_suffix_of_the_dotted_path():
    assert inc.module_names("src/pkg/sub/mod.py") == {
        "src.pkg.sub.mod", "pkg.sub.mod", "sub.mod", "mod"}
    assert inc.module_names("src/pkg/__init__.py") == {"src.pkg", "pkg"}
    assert inc.module_names("__init__.py") == set()


def test_imports_resolve_absolute_from_and_relative_forms(tmp_path: Path):
    _write(tmp_path, {
        "src/pkg/__init__.py": "from .core import run\n",
        "src/pkg/core.py": "def run():\n    pass\n",
        "src/pkg/util.py": "X = 1\n",
        "src/pkg/sub/__init__.py": "",
        "src/pkg/sub/leaf.py": "from ..util import X\nfrom .. import core\n",
        "app.py": "import pkg.core\nfrom pkg import util as u\nimport os\n",
        "broken.py": "def (:\n",
    })
    index = inc.ImportIndex.scan(tmp_path)
    assert index.imports_of("app.py") >= {"src/pkg/core.py", "src/pkg/__init__.py",
                                          "src/pkg/util.py"}
    assert "src/pkg/util.py" in index.imports_of("src/pkg/sub/leaf.py")
    assert "src/pkg/core.py" in index.imports_of("src/pkg/sub/leaf.py")
    assert index.imports_of("src/pkg/__init__.py") == {"src/pkg/core.py"}
    # A file that does not parse imports nothing that can be seen.
    assert index.imports_of("broken.py") == set()
    assert index.importers_of({"src/pkg/core.py"}) >= {"app.py", "src/pkg/__init__.py",
                                                       "src/pkg/sub/leaf.py"}


def test_importers_reach_through_reexporting_init_files(tmp_path: Path):
    _write(tmp_path, {
        "pkg/__init__.py": "from .impl import helper\n",
        "pkg/impl.py": "def helper():\n    pass\n",
        "user.py": "from pkg import helper\n\ndef go():\n    helper()\n",
        "other.py": "X = 1\n",
    })
    index = inc.ImportIndex.scan(tmp_path)
    dirty = index.importers_of({"pkg/impl.py"})
    assert "user.py" in dirty and "pkg/__init__.py" in dirty
    assert "other.py" not in dirty


def test_context_follows_a_package_init_to_what_it_reexports(tmp_path: Path):
    _write(tmp_path, {
        "pkg/__init__.py": "from .impl import helper\n",
        "pkg/impl.py": "from .deep import x\n\ndef helper():\n    pass\n",
        "pkg/deep.py": "x = 1\n",
        "user.py": "import pkg\n",
    })
    index = inc.ImportIndex.scan(tmp_path)
    # One level from user.py reaches pkg/__init__.py, and through it impl.py
    # (an __init__ is followed without counting a level), but not deep.py.
    assert index.closure({"user.py"}, 1) == {"pkg/__init__.py", "pkg/impl.py"}
    assert "pkg/deep.py" in index.closure({"user.py"}, 2)


# --- planning ---------------------------------------------------------------


@pytest.fixture
def small_tree(tmp_path: Path) -> Path:
    _write(tmp_path, {
        "pyproject.toml": "[project]\nname = 'x'\n",
        "main.py": "from service import route\n\ndef run(x):\n    return route(x)\n",
        "service.py": "from providers import left\n\ndef route(x):\n    return left(x)\n",
        "providers.py": "def left(x):\n    return x + 1\n",
        "lonely.py": "def alone():\n    return 1\n",
        "README.txt": "notes\n",
        "pkg/__init__.py": "",
    })
    return tmp_path


def test_a_modified_file_redoes_itself_and_its_importers(small_tree: Path):
    plan = inc.plan_update(small_tree, {"providers.py": "modified"})
    assert plan.refused is None
    assert plan.redo == {"providers.py", "service.py"}
    assert "lonely.py" not in plan.redo
    # Context: what the redone files import, every __init__.py, the manifest.
    assert {"pkg/__init__.py", "pyproject.toml"} <= plan.context


def test_a_deleted_file_redoes_the_files_that_imported_it(small_tree: Path):
    (small_tree / "providers.py").unlink()
    plan = inc.plan_update(small_tree, {"providers.py": "deleted"})
    assert plan.deleted == {"providers.py"}
    assert plan.redo == {"service.py"}


def test_an_added_file_redoes_the_files_whose_imports_now_reach_it(small_tree: Path):
    _write(small_tree, {
        "alt.py": "def right(x):\n    return x\n",
        "service.py": "from alt import right\n\ndef route(x):\n    return right(x)\n",
    })
    plan = inc.plan_update(small_tree, {"alt.py": "added", "service.py": "modified"})
    assert plan.redo == {"alt.py", "service.py", "main.py"}


@pytest.mark.parametrize("changes, reason", [
    ({"pyproject.toml": "modified"}, "pyproject.toml"),
    ({"setup.py": "added"}, "setup.py"),
    ({"pkg/new/__init__.py": "added"}, "__init__.py"),
    ({"pkg/__init__.py": "deleted"}, "__init__.py"),
    ({"web/app.js": "modified"}, "web/app.js"),
])
def test_changes_it_cannot_patch_are_refused(small_tree: Path, changes, reason):
    plan = inc.plan_update(small_tree, changes)
    assert plan.refused is not None and reason in plan.refused


def test_a_module_named_setup_inside_a_package_is_not_a_manifest(small_tree: Path):
    """``pkg/setup.py`` beside an ``__init__.py`` is an ordinary module; only a
    ``setup.py`` outside any package can declare source roots."""
    _write(small_tree, {"pkg/setup.py": "def configure():\n    return 1\n"})
    plan = inc.plan_update(small_tree, {"pkg/setup.py": "added"})
    assert plan.refused is None
    assert plan.redo == {"pkg/setup.py"}


def test_a_file_no_analyzer_reads_is_ignored(small_tree: Path):
    plan = inc.plan_update(small_tree, {"README.txt": "modified", "lonely.py": "modified"})
    assert plan.refused is None
    assert plan.redo == {"lonely.py"}


def test_a_markdown_file_is_redone_alone(small_tree: Path):
    """A Markdown file's nodes and edges come from that file alone (its links
    point at external-shaped ids, and no linker reads Markdown), so it is
    redone by itself, with no importers, and never refused."""
    _write(small_tree, {"docs/guide.md": "# Guide\n\nSee [main](../main.py).\n"})
    plan = inc.plan_update(small_tree, {"docs/guide.md": "modified",
                                        "lonely.py": "modified"})
    assert plan.refused is None
    assert plan.redo == {"docs/guide.md", "lonely.py"}
    (small_tree / "docs/guide.md").unlink()
    gone = inc.plan_update(small_tree, {"docs/guide.md": "deleted"})
    assert gone.refused is None
    assert gone.deleted == {"docs/guide.md"} and gone.redo == frozenset()


# --- ids and remapping --------------------------------------------------------


def test_location_free_key_drops_the_span_and_counts_occurrences():
    ids = ["python:a.py:1-2:f:function", "python:a.py:5-9:f:function",
           "python:a.py:3-3:git init:call_site", "python:<external>:0-0:x:external"]
    keys = inc.location_free_keys(ids)
    assert keys["python:a.py:1-2:f:function"] == ("python", "a.py", "f", "function", 0)
    assert keys["python:a.py:5-9:f:function"] == ("python", "a.py", "f", "function", 1)
    assert keys["python:a.py:3-3:git init:call_site"][2] == "git init"
    assert inc.location_free_keys(["not-an-id"]) == {"not-an-id": ("not-an-id",)}


# --- merge ------------------------------------------------------------------


def _node(ident: str, path: str | None, **extra) -> dict:
    return {"id": ident, "path": path, **extra}


def _edge(src: str, dst: str, kind: str = "calls") -> dict:
    return {"src": src, "dst": dst, "type": kind}


def test_merge_replaces_redone_files_and_remaps_edges_into_them():
    old = {
        "nodes": [_node("python:a.py:1-2:fa:function", "a.py"),
                  _node("python:b.py:1-2:fb:function", "b.py"),
                  _node("python:b.py:4-5:gone:function", "b.py"),
                  _node("js:w.js:1-2:h:function", "w.js"),
                  _node("python:<external>:0-0:os:external_symbol", "<external>"),
                  _node("python:<external>:0-0:sys:external_symbol", "<external>")],
        "edges": [_edge("python:a.py:1-2:fa:function", "python:b.py:1-2:fb:function"),
                  _edge("python:a.py:1-2:fa:function", "python:b.py:4-5:gone:function"),
                  _edge("js:w.js:1-2:h:function", "python:b.py:1-2:fb:function"),
                  _edge("python:b.py:1-2:fb:function", "js:w.js:1-2:h:function", "http"),
                  _edge("python:b.py:4-5:gone:function",
                        "python:<external>:0-0:sys:external_symbol")],
    }
    # b.py was edited: fb moved down two lines, gone was removed, and fb now
    # calls os.
    subset = {
        "nodes": [_node("python:b.py:3-4:fb:function", "b.py"),
                  _node("python:<external>:0-0:os:external_symbol", "<external>"),
                  _node("python:ctx.py:1-1:c:function", "ctx.py")],
        "edges": [_edge("python:b.py:3-4:fb:function",
                        "python:<external>:0-0:os:external_symbol"),
                  _edge("python:ctx.py:1-1:c:function", "python:b.py:3-4:fb:function")],
    }
    plan = inc.Plan(redo=frozenset({"b.py"}), context=frozenset({"ctx.py"}),
                    deleted=frozenset(), refused=None)
    merged = inc.merge(old, subset, plan)
    ids = [n["id"] for n in merged["nodes"]]
    assert "python:b.py:3-4:fb:function" in ids
    assert "python:b.py:4-5:gone:function" not in ids
    # A shared node no edge reaches any more goes; one a new edge reaches stays.
    assert "python:<external>:0-0:sys:external_symbol" not in ids
    assert "python:<external>:0-0:os:external_symbol" in ids
    pairs = {(e["src"], e["dst"]) for e in merged["edges"]}
    # Into the edited file: remapped through the location-free key.
    assert ("python:a.py:1-2:fa:function", "python:b.py:3-4:fb:function") in pairs
    assert ("js:w.js:1-2:h:function", "python:b.py:3-4:fb:function") in pairs
    # Into a removed symbol: gone.
    assert not any(dst == "python:b.py:4-5:gone:function" for _, dst in pairs)
    # Out of the edited file to a file the subset never saw: kept, remapped.
    assert ("python:b.py:3-4:fb:function", "js:w.js:1-2:h:function") in pairs
    # The subset's own edge out of the edited file.
    assert ("python:b.py:3-4:fb:function", "python:<external>:0-0:os:external_symbol") in pairs
    # Context files' edges are not taken from the subset.
    assert not any(src.startswith("python:ctx.py") for src, _ in pairs)
    assert not any(n["path"] == "ctx.py" for n in merged["nodes"])


def test_merge_drops_a_deleted_file_and_edges_that_reached_it():
    old = {
        "nodes": [_node("python:a.py:1-2:fa:function", "a.py"),
                  _node("python:d.py:1-2:fd:function", "d.py")],
        "edges": [_edge("python:a.py:1-2:fa:function", "python:d.py:1-2:fd:function"),
                  _edge("python:d.py:1-2:fd:function", "python:a.py:1-2:fa:function")],
    }
    plan = inc.Plan(redo=frozenset(), context=frozenset(), deleted=frozenset({"d.py"}),
                    refused=None)
    merged = inc.merge(old, {"nodes": [], "edges": []}, plan)
    assert [n["id"] for n in merged["nodes"]] == ["python:a.py:1-2:fa:function"]
    assert merged["edges"] == []


def test_merge_puts_an_added_file_after_the_kept_nodes():
    old = {"nodes": [_node("python:a.py:1-1:a:function", "a.py")], "edges": []}
    subset = {"nodes": [_node("python:n.py:1-1:n:function", "n.py")], "edges": []}
    plan = inc.Plan(redo=frozenset({"n.py"}), context=frozenset(), deleted=frozenset(),
                    refused=None)
    merged = inc.merge(old, subset, plan)
    assert [n["path"] for n in merged["nodes"]] == ["a.py", "n.py"]


def test_merge_keeps_edges_whose_source_is_no_node_and_adds_new_shared_nodes():
    old = {"nodes": [_node("python:a.py:1-1:a:function", "a.py")],
           "edges": [_edge("loose", "python:a.py:1-1:a:function")]}
    subset = {"nodes": [_node("python:a.py:2-2:a:function", "a.py"),
                        _node("python:<external>:0-0:json:external_symbol", "<external>")],
              "edges": [_edge("python:a.py:2-2:a:function",
                              "python:<external>:0-0:json:external_symbol")]}
    plan = inc.Plan(redo=frozenset({"a.py"}), context=frozenset(), deleted=frozenset(),
                    refused=None)
    merged = inc.merge(old, subset, plan)
    assert ("loose", "python:a.py:2-2:a:function") in {(e["src"], e["dst"])
                                                       for e in merged["edges"]}
    assert "python:<external>:0-0:json:external_symbol" in {n["id"] for n in merged["nodes"]}


def test_merge_refuses_a_refused_plan():
    plan = inc.Plan(redo=frozenset(), context=frozenset(), deleted=frozenset(),
                    refused="pyproject.toml changed")
    with pytest.raises(inc.UpdateRefused, match=r"pyproject\.toml"):
        inc.merge({"nodes": [], "edges": []}, {"nodes": [], "edges": []}, plan)


# --- update without a real survey -------------------------------------------


def test_update_surveys_only_the_redone_and_context_files(small_tree: Path, monkeypatch):
    seen: list[set[str]] = []

    def fake_survey(tree: Path, work: Path, *, workers=None) -> dict:
        seen.append({p.relative_to(tree).as_posix() for p in tree.rglob("*") if p.is_file()})
        return {"nodes": [], "edges": []}

    monkeypatch.setattr(inc, "survey", fake_survey)
    old = {"nodes": [_node("python:lonely.py:1-2:alone:function", "lonely.py")], "edges": []}
    work = small_tree.parent / "work"
    (work / "tree" / "stale").mkdir(parents=True)
    # whole_share above 1: never survey whole (the next test covers that).
    merged, plan = inc.update(small_tree, old, {"providers.py": "modified"}, work,
                              whole_share=2.0)
    assert seen[0] == plan.redo | plan.context
    assert merged["nodes"] == old["nodes"]
    # Without a work directory a temporary one is used.
    inc.update(small_tree, old, {"providers.py": "modified"}, whole_share=2.0)
    assert len(seen) == 2
    # Nothing to redo (a file no analyzer reads) surveys nothing.
    merged, plan = inc.update(small_tree, old, {"README.txt": "modified"})
    assert (plan.redo, len(seen)) == (frozenset(), 2)
    with pytest.raises(inc.UpdateRefused):
        inc.update(small_tree, old, {"pyproject.toml": "modified"})


def test_an_update_that_would_redo_most_files_surveys_the_whole_tree(
        small_tree: Path, monkeypatch):
    """When the redone and context files are at least ``whole_share`` of the
    tree's Python files, the subset survey costs what a full one does (the
    tracker's docstring commits redid all 139 of its files), so the tree is
    surveyed whole and the plan says so."""
    seen: list[Path] = []

    def fake_survey(tree: Path, work: Path, *, workers=None) -> dict:
        seen.append(tree)
        return {"nodes": [_node("python:main.py:1-2:run:function", "main.py")], "edges": []}

    monkeypatch.setattr(inc, "survey", fake_survey)
    old = {"nodes": [], "edges": []}
    merged, plan = inc.update(small_tree, old, {"providers.py": "modified"},
                              small_tree.parent / "work", whole_share=0.5)
    assert plan.whole and seen == [small_tree]
    assert merged == {"nodes": [_node("python:main.py:1-2:run:function", "main.py")],
                      "edges": []}
    _, small = inc.update(small_tree, old, {"lonely.py": "modified"},
                          small_tree.parent / "work2", whole_share=0.9)
    assert not small.whole and seen[-1] != small_tree
    # Without a work directory the whole survey runs in a temporary one.
    _, plan = inc.update(small_tree, old, {"providers.py": "modified"}, whole_share=0.5)
    assert plan.whole and seen[-1] == small_tree


def test_survey_passes_the_worker_cap(tmp_path: Path, monkeypatch):
    calls: list[dict] = []

    def fake_run(argv, env, stdout, stderr, check):
        calls.append(env)
        Path(argv[argv.index("--out") + 1]).write_text('{"nodes": [], "edges": []}')

    monkeypatch.setattr(inc.subprocess, "run", fake_run)
    assert inc.survey(tmp_path, tmp_path / "w", workers=1) == {"nodes": [], "edges": []}
    assert calls[0]["HYPERGUMBO_MAX_WORKERS"] == "1"


# --- real surveys: the field report's six-step sequence -----------------------

_BASE = {
    "main.py": "from service import route\n\ndef run(x):\n    return route(x)\n",
    "service.py": "from providers import left, right\n\ndef route(x):\n    return left(x)\n",
    "providers.py": "def left(x):\n    return x + 1\n\ndef right(x):\n    return x + 2\n",
    "test_main.py": "from main import run\n\ndef test_run():\n    assert run(3) > 0\n",
}
_STEPS = [
    {"service.py": _BASE["service.py"].replace("return left", "return right")},
    {"providers.py": "def left(x):\n    return x + 1\n\ndef right(x, y):\n    return x + y\n",
     "service.py": "from providers import left, right\n\ndef route(x):\n"
                   "    return right(x, 2)\n"},
    {"alt.py": "def right(x, y):\n    return x + y\n",
     "providers.py": "def left(x):\n    return x + 1\n",
     "service.py": "from alt import right\n\ndef route(x):\n    return right(x, 2)\n"},
    {"alt.py": None,
     "service.py": "from providers import left\n\ndef route(x):\n    return left(x)\n"},
    {"providers.py": "def plus(x):\n    return x + 1\n",
     "service.py": "from providers import plus\n\ndef route(x):\n    return plus(x)\n"},
    {"main.py": "from service import route\n\nhandlers = {\"start\": route}\n\n"
                "def run(x):\n    return handlers[\"start\"](x)\n"},
]


@pytest.mark.skipif(shutil.which("hypergumbo") is None, reason="needs the hypergumbo command")
def test_six_step_sequence_answers_like_a_full_run(tmp_path: Path):
    """Each step is applied to the tree, the stored graph is updated from the
    step's changes alone, and the update is compared with a full survey of
    the same tree. The field report's prototype failed step 4 (a deleted
    module) because it redid only the edited files."""
    tree = tmp_path / "tree"
    tree.mkdir()
    _write(tree, dict(_BASE))
    graph = inc.survey(tree, tmp_path / "work-0")
    for number, step in enumerate(_STEPS, 1):
        before = {p for p in step if (tree / p).exists()}
        _write(tree, step)
        changes = {p: ("deleted" if text is None else "modified" if p in before else "added")
                   for p, text in step.items()}
        # A six-file tree: any edit is half of it, so whole surveys are off.
        graph, plan = inc.update(tree, graph, changes, tmp_path / f"work-{number}",
                                 whole_share=2.0)
        full = inc.survey(tree, tmp_path / f"full-{number}")
        answers = compare_answers(graph, full)
        assert answers.equal, (number, plan, json.dumps(answers.as_dict())[:2000])
        graph_level = compare_graphs(graph, full)
        assert graph_level.equal, (number, json.dumps(graph_level.as_dict())[:2000])
