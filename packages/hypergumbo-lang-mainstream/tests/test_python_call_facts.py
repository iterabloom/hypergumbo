# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the Python analyzer binds itself and what it reports (ADR-0064, batch 5b).

An import names a FILE of the tree, exactly, or nothing of it
(``_ModuleFiles``): the module roots are the deepest source root, every
``src`` directory and the repository root, and the importer's own
``sys.path`` directory comes first. The dotted-suffix match that bound
``from json import dumps`` to an in-tree ``pkg/json.py`` is gone from the
calls, and so is the base-class pick of a namesake by one holder, by path or
by id.

Each file hands over its table (``ImportScope``, a table of files). Every
call the analyzer does not bind goes out through ``make_unresolved_edge``
with the facts the call site has:

* ``mod.f()`` / ``name.m()`` / ``root.a.m()`` on an import: ``qualifier`` as
  written;
* ``self.m()``: ``enclosing_class``; ``super().m()``: ``enclosing_class`` and
  ``super_receiver``; ``self.field.m()`` on an inherited field:
  ``inherited_field_receiver``;
* a typed receiver: ``receiver_type_hint``;
* a bare call: no fact (the shared pass reads the table by the name).

The first part pins the table and each route at the analyzer; the second runs
the whole pipeline with a NAMESAKE beside each target, so that a bind by name
would show as wrong or as a tie.
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
from __future__ import annotations

import ast
import json
from collections import Counter
from pathlib import Path

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.import_scope import MODULES_ARE_FILES
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.py import (
    _ModuleFiles,
    _detect_source_roots,
    _extract_file_analysis,
    _import_scope,
    analyze_python,
)


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _analyze(root: Path, files: dict[str, str]):
    _write(root, files)
    return analyze_python(root)


def _edges(result, src_path: str) -> list[Edge]:
    return [
        e for e in result.edges
        if e.edge_type in ("calls", "instantiates")
        and e.src.split(":")[1].endswith(f"/{src_path}")
    ]


def _stub(edges: list[Edge], callee: str, line: int | None = None) -> Edge:
    """The one unresolved stub of ``callee`` (on ``line``)."""
    found = [
        e for e in edges if not e.is_resolved and (e.meta or {}).get("callee_name") == callee
        and (line is None or e.line == line)
    ]
    assert len(found) == 1, [(e.line, e.dst, e.meta) for e in edges]
    return found[0]


def _facts(edge: Edge) -> dict:
    return {k: v for k, v in (edge.meta or {}).items()
            if k not in ("callee_name", "callee_token", "access_mode", "io_mode",
                         "call_arg_shape")}


def _resolved_to(edges: list[Edge], line: int) -> list[str]:
    return [e.dst for e in edges if e.is_resolved and e.line == line]


# --- the module a dotted name names -------------------------------------------


def _modules(root: Path, files: dict[str, str], declared: tuple[str, ...] = ()) -> _ModuleFiles:
    _write(root, files)
    roots = _detect_source_roots(root)
    analyses = {}
    for rel in files:
        if not rel.endswith(".py"):
            continue
        analysis, _ = _extract_file_analysis(root / rel, root, roots)
        assert analysis is not None
        analyses[root / rel] = analysis
    return _ModuleFiles(analyses, root, roots, {}, frozenset(declared))


def test_a_module_names_one_file_under_the_roots_or_nothing(tmp_path: Path) -> None:
    modules = _modules(tmp_path, {
        "src/poetry/core.py": "def f(): pass\n",           # a namespace package under src/
        "pkg/__init__.py": "",
        "pkg/json.py": "def dumps(x): pass\n",
        "a/src/dup/util.py": "", "b/src/dup/util.py": "",   # two src dirs: a tie
        "backend/app/__init__.py": "", "backend/app/crud.py": "",
    })
    importer = tmp_path / "pkg" / "json.py"
    assert modules.file_for("poetry.core", importer) == tmp_path / "src/poetry/core.py"
    assert modules.file_for("src.poetry.core", importer) == tmp_path / "src/poetry/core.py"
    assert modules.file_for("pkg", importer) == tmp_path / "pkg/__init__.py"
    assert modules.file_for("pkg.json", importer) == tmp_path / "pkg/json.py"
    # No dotted-suffix match: ``json`` is a library's, ``app.crud`` names no root's file.
    assert modules.file_for("json", importer) is None
    assert modules.file_for("app.crud", importer) is None
    assert modules.file_for("dup.util", importer) is None
    assert modules.file_for("", importer) is None
    assert modules.symbol("pkg.json", "dumps", importer) is not None
    assert modules.symbol("pkg.json", "<module>", importer) is None


def test_a_test_files_own_directory_comes_first(tmp_path: Path) -> None:
    modules = _modules(tmp_path, {
        "tests/helpers.py": "def h(): pass\n",
        "tests/test_a.py": "from helpers import h\n",
        "helpers.py": "def h(): pass\n",
    })
    test_file = tmp_path / "tests/test_a.py"
    assert modules.file_for("helpers", test_file) == tmp_path / "tests/helpers.py"
    # A file that is no test and no script does not get its directory on the path.
    assert modules.file_for("helpers", tmp_path / "helpers.py") == tmp_path / "helpers.py"


# A module no entry of the modelled path holds (ADR-0064, open question 4,
# option b): harbor's two layouts, each with a namesake elsewhere in the tree.
_STARTED_FROM_OUTSIDE = {
    # A package whose files import a sibling by its bare name: the test
    # runner puts the directory on PYTHONPATH.
    "checks/api/library/__init__.py": "",
    "checks/api/library/base.py": "def setup(): pass\n",
    "checks/api/library/project.py": "import base\ndef run():\n    base.setup()\n",
    "other/base.py": "def setup(): pass\n",
    # A script directory that is also a package: main.py is run from inside it.
    "make/prepare/__init__.py": "",
    "make/prepare/main.py": "from utils.misc import fmt\nif __name__ == '__main__':\n    fmt()\n",
    "make/prepare/g.py": "X = 1\n",
    "make/prepare/utils/__init__.py": "",
    "make/prepare/utils/misc.py": "def fmt(): pass\n",
    "make/prepare/utils/configs.py": "from utils.misc import fmt\nimport g\ndef load():\n    fmt()\n",
    "make/g.py": "X = 2\n",
    "elsewhere/utils/__init__.py": "",
    "elsewhere/utils/misc.py": "def fmt(): pass\n",
}


def test_a_module_no_path_entry_holds_is_asked_of_the_importers_ancestors(tmp_path: Path) -> None:
    modules = _modules(tmp_path, _STARTED_FROM_OUTSIDE)
    library, prepare = tmp_path / "checks/api/library", tmp_path / "make/prepare"
    # The importer's own directory first.
    assert modules.file_for("base", library / "project.py") == library / "base.py"
    # Then each directory above it, nearest first: ``utils/`` holds no
    # ``utils/misc.py``, ``prepare/`` does; ``prepare/g.py`` is nearer than ``make/g.py``.
    assert modules.file_for("utils.misc", prepare / "utils/configs.py") == prepare / "utils/misc.py"
    assert modules.file_for("utils", prepare / "utils/configs.py") == prepare / "utils/__init__.py"
    assert modules.file_for("g", prepare / "utils/configs.py") == prepare / "g.py"
    assert modules.file_for("utils.misc", prepare / "main.py") == prepare / "utils/misc.py"
    # A file with no such module above it is not given one from elsewhere.
    assert modules.file_for("base", tmp_path / "make/g.py") is None
    assert modules.file_for("utils.misc", tmp_path / "other/base.py") is None


def test_the_ancestors_are_not_asked_for_a_library_or_a_module_the_path_holds(tmp_path: Path) -> None:
    files = {
        "pkg/__init__.py": "",
        "pkg/json.py": "def dumps(x): pass\n",          # a standard-library name
        "pkg/yaml.py": "def load(x): pass\n",           # a declared dependency's name
        "pkg/xml/etree.py": "def parse(x): pass\n",     # a submodule of a standard-library package
        "pkg/attr.py": "def s(x): pass\n",              # an undeclared name: asked
        "pkg/mod.py": "import json\nimport yaml\nimport attr\nimport top\n",
        "pkg/top.py": "def near(): pass\n",
        "top.py": "def far(): pass\n",                  # the roots entry holds ``top``
    }
    modules = _modules(tmp_path, files, declared=("yaml",))
    importer = tmp_path / "pkg/mod.py"
    assert modules.file_for("json", importer) is None
    # The TOP-LEVEL name decides: ``xml.etree`` is the standard library's,
    # though ``etree`` alone is no module of it.
    assert modules.file_for("xml.etree", importer) is None
    assert modules.file_for("yaml", importer) is None
    assert modules.file_for("attr", importer) == tmp_path / "pkg/attr.py"
    # A module the modelled path holds is that entry's, not a nearer file's.
    assert modules.file_for("top", importer) == tmp_path / "top.py"
    # With nothing declared, the dependency's name is one more undeclared module.
    assert _modules(tmp_path / "bare", files).file_for("yaml", tmp_path / "bare/pkg/mod.py") == (
        tmp_path / "bare/pkg/yaml.py"
    )


def _catalogue_loads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every ``load_catalog`` call made from here on (the language asked)."""
    from hypergumbo_core import io_boundary

    loads: list[str] = []
    real = io_boundary.load_catalog

    def counting(language: str, *args: object, **kwargs: object):
        loads.append(language)
        return real(language, *args, **kwargs)

    monkeypatch.setattr(io_boundary, "load_catalog", counting)
    return loads


def test_a_lookup_reads_no_catalogue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The standard-library names are read when the table is built. A lookup
    that no path entry answers (every library module a file imports) asks the
    table, and ``load_catalog`` reads its files on every call: one read per
    lookup is most of a run's time on a large tree."""
    modules = _modules(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/json.py": "def dumps(x): pass\n",
        "pkg/attr.py": "def s(x): pass\n",
        "pkg/mod.py": "import json\nimport attr\n",
    })
    importer = tmp_path / "pkg/mod.py"
    loads = _catalogue_loads(monkeypatch)
    for _ in range(3):
        assert modules.file_for("json", importer) is None
        assert modules.file_for("os.path", importer) is None
        assert modules.file_for("attr", importer) == tmp_path / "pkg/attr.py"
    assert loads == []


def test_a_run_loads_the_catalogue_as_often_for_many_library_calls_as_for_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End to end: the number of catalogue loads of a run does not follow the
    number of files, imports or calls that name a library module."""
    loads = _catalogue_loads(monkeypatch)
    _analyze(tmp_path / "one", {"a.py": "import os\ndef f():\n    os.getcwd()\n"})
    for_one = len(loads)
    _analyze(tmp_path / "many", {
        f"m{i}.py": (
            "import os\nimport json\nimport re\nfrom collections import OrderedDict\n"
            "def f(x):\n    os.getcwd()\n    json.dumps(x)\n    re.compile(x)\n"
            "    return OrderedDict(), os.path.join(x, x)\n"
        )
        for i in range(6)
    })
    assert len(loads) - for_one == for_one


def test_calls_through_an_import_started_from_outside_bind_the_neighbour(tmp_path: Path) -> None:
    """End to end, with the project's manifest read: the calls of harbor's two
    layouts reach the neighbour, marked ``import``; a declared dependency's
    name with a file beside the importer stays the library's."""
    nodes, edges = _map(tmp_path, {
        **_STARTED_FROM_OUTSIDE,
        "pyproject.toml": "[project]\nname = 'x'\nversion = '0'\ndependencies = ['requests']\n",
        "checks/api/library/requests.py": "def get(u): pass\n",
        "checks/api/library/client.py": "import requests\ndef fetch():\n    requests.get('u')\n",
    })
    assert _resolved(nodes, edges, 3, "checks/api/library/project.py") == {
        ("checks/api/library/base.py", "setup", "import"),
    }
    assert _resolved(nodes, edges, 4, "make/prepare/utils/configs.py") == {
        ("make/prepare/utils/misc.py", "fmt", "import"),
    }
    assert _resolved(nodes, edges, 3, "make/prepare/main.py") == {
        ("make/prepare/utils/misc.py", "fmt", "import"),
    }
    assert _resolved(nodes, edges, 3, "checks/api/library/client.py") == set()


def test_a_package_under_a_test_directory_imports_its_sibling(tmp_path: Path) -> None:
    """harbor's ``tests/apitests/python/library``: a package below ``tests/``.
    pytest's basedir is the first directory above it that is no package, and
    it does not hold ``base``; the importer's own directory does."""
    nodes, edges = _map(tmp_path, {
        "tests/apitests/library/__init__.py": "",
        "tests/apitests/library/base.py": "def setup(): pass\n",
        "tests/apitests/library/project.py": "import base\ndef run():\n    base.setup()\n",
        "other/base.py": "def setup(): pass\n",
    })
    assert _resolved(nodes, edges, 3, "tests/apitests/library/project.py") == {
        ("tests/apitests/library/base.py", "setup", "import"),
    }


def test_a_name_is_followed_through_what_a_package_passes_on(tmp_path: Path) -> None:
    modules = _modules(tmp_path, {
        "pkg/__init__.py": "from .impl import Thing\nfrom .gone import Missing\n",
        "pkg/impl.py": "class Thing: pass\n",
    })
    importer = tmp_path / "main.py"
    found = modules.symbol("pkg", "Thing", importer)
    assert found is not None and found.path.endswith("pkg/impl.py")
    assert modules.symbol("pkg", "Missing", importer) is None
    assert modules.symbol("pkg", "Absent", importer) is None


# --- the table ------------------------------------------------------------------


_TABLE_TREE = {
    "pkg/__init__.py": "from .impl import Thing\nhelper = 1\n",
    "pkg/impl.py": "class Thing: pass\n",
    "pkg/sub.py": "def f(): pass\n",
    "pkg/helper.py": "def g(): pass\n",
    "pkg/listed.py": "__all__ = ['a', 'b']\ndef a(): pass\ndef b(): pass\n",
    "pkg/open.py": "def c(): pass\n",
    "main.py": (
        "import pkg.sub\nimport pkg.impl as pi\nimport os.path\nimport json as j\n"
        "from pkg import sub as s, Thing, helper\nfrom pkg.impl import Thing as T\n"
        "from pkg.listed import *\nfrom pkg.open import *\nfrom os import sep\n"
        "from pkg.nothere import *\n"
        "def later():\n    from pkg.sub import f\n"
    ),
    "pkg/rel.py": "from . import sub\nfrom .impl import Thing\nfrom .. import beyond\n",
}


def test_every_kind_of_import_is_in_the_table_as_a_file(tmp_path: Path) -> None:
    result = _analyze(tmp_path, _TABLE_TREE)
    scope = result.import_scopes[str(tmp_path / "main.py")]
    assert scope.module_kind == MODULES_ARE_FILES
    assert not scope.library_names_screened
    assert scope.namespace("pkg") == "pkg/__init__.py"
    assert scope.namespace("pkg.sub") == "pkg/sub.py"
    assert scope.namespace("pi") == "pkg/impl.py"
    assert scope.namespace("s") == "pkg/sub.py"
    assert scope.namespace("os") is None and scope.namespace("j") is None
    thing = scope.named("Thing")
    assert thing is not None and (thing.module, thing.name) == ("pkg/__init__.py", "Thing")
    aliased = scope.named("T")
    assert aliased is not None and (aliased.module, aliased.name) == ("pkg/impl.py", "Thing")
    # ``pkg`` declares ``helper`` itself: the attribute, not the submodule.
    bound = scope.named("helper")
    assert bound is not None and bound.module == "pkg/__init__.py"
    assert scope.namespace("helper") is None
    assert scope.named("a") is not None and scope.named("c") is None
    assert scope.wildcard_modules == ("pkg/open.py",)
    assert scope.named("sep") is None
    # A function-local import is a binding of the file, as the analyzer's own maps read it.
    local = scope.named("f")
    assert local is not None and local.module == "pkg/sub.py"
    rel = result.import_scopes[str(tmp_path / "pkg/rel.py")]
    assert rel.namespace("sub") == "pkg/sub.py"
    assert rel.named("Thing") is not None
    # Every file has a table, an empty one included.
    assert set(result.import_scopes) == {str(tmp_path / p) for p in _TABLE_TREE}


def test_the_table_counts_what_it_leaves_out(tmp_path: Path) -> None:
    files = {
        **_TABLE_TREE,
        "a/src/dup/util.py": "", "b/src/dup/util.py": "",
        "tests/helpers.py": "", "helpers.py": "",
        "tests/test_x.py": "import dup.util\nimport helpers\nfrom . import x\n",
    }
    _write(tmp_path, files)
    roots = _detect_source_roots(tmp_path)
    analyses = {}
    for rel in files:
        analysis, _ = _extract_file_analysis(tmp_path / rel, tmp_path, roots)
        assert analysis is not None
        analyses[tmp_path / rel] = analysis
    modules = _ModuleFiles(analyses, tmp_path, roots, {})
    counts: Counter[str] = Counter()
    for rel in ("main.py", "pkg/rel.py", "tests/test_x.py"):
        _import_scope(tmp_path / rel, analyses[tmp_path / rel], modules, counts)
    assert counts["tie"] >= 1
    assert counts["several_entries"] >= 1
    assert counts["relative_unresolved"] == 1  # ``from .. import beyond`` above ``pkg``
    assert counts["library"] >= 4
    assert counts["recorded"] >= 10


# --- the calls the analyzer binds itself -----------------------------------------


def test_an_import_binds_the_file_it_names_and_no_suffix_namesake(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/json.py": "def dumps(x): pass\n",
        "backend/app/__init__.py": "",
        "backend/app/crud.py": "def create(): pass\n",
        "main.py": (
            "from json import dumps\nfrom app.crud import create\nimport json\n"
            "def run():\n    dumps(1)\n    create()\n    json.loads('')\n"
        ),
    })
    edges = _edges(result, "main.py")
    assert not [e for e in edges if e.is_resolved]
    assert _stub(edges, "dumps").dst == "python:json:0-0:dumps:unresolved"
    assert _stub(edges, "create").dst == "python:app.crud:0-0:create:unresolved"
    assert _facts(_stub(edges, "loads")) == {"call_construct": "method", "qualifier": "json"}


def test_a_name_an_init_passes_on_binds_where_it_is_declared(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "pkg/__init__.py": "from .impl import make\n",
        "pkg/impl.py": "def make(): pass\n",
        "other/impl.py": "def make(): pass\n",
        "main.py": "from pkg import make\ndef run():\n    make()\n",
    })
    (target,) = _resolved_to(_edges(result, "main.py"), 3)
    assert "pkg/impl.py" in target


# --- the stubs and their facts ------------------------------------------------------


def test_every_stub_names_its_callee_and_says_what_the_site_writes(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "lib/__init__.py": "",
        "lib/mod.py": "class Base:\n    def __init__(self): pass\n    def go(self): pass\n",
        "main.py": (
            "import os\nimport os.path\nimport lib.mod\nfrom lib import mod\nfrom os import environ\n"
            "from lib.mod import Base\n"
            "class C(Base):\n"
            "    def __init__(self):\n"
            "        super().__init__()\n"
            "        super(C, self).go()\n"
            "        self.inherited()\n"
            "        self.conn.send()\n"
            "    @staticmethod\n"
            "    def s():\n"
            "        super().go()\n"
            "def run(b: Base, x):\n"
            "    os.getcwd()\n"
            "    os.Thing()\n"
            "    os.path.join('a')\n"
            "    mod.absent()\n"
            "    environ.get('k')\n"
            "    b.missing()\n"
            "    x.anything()\n"
            "    len(x)\n"
            "    unknown_name()\n"
            "    Base.absent_cls()\n"
            "    super(Other, x).go()\n"
            "    lib.mod.nothing()\n"
        ),
    })
    edges = _edges(result, "main.py")
    init = _stub(edges, "__init__", 9)
    assert _facts(init)["enclosing_class"] == "C" and _facts(init)["super_receiver"] is True
    assert _facts(init)["enclosing_class_id"].endswith(":C:class")
    assert init.evidence_type == "ast_call_direct"
    assert _facts(_stub(edges, "go", 10))["super_receiver"] is True
    assert _facts(_stub(edges, "inherited"))["enclosing_class"] == "C"
    assert _facts(_stub(edges, "send"))["inherited_field_receiver"] == "conn"
    assert "super_receiver" not in _facts(_stub(edges, "go", 15))
    assert "super_receiver" not in _facts(_stub(edges, "go", 27))
    assert _facts(_stub(edges, "getcwd")) == {"call_construct": "method", "qualifier": "os"}
    ctor = _stub(edges, "Thing")
    assert ctor.edge_type == "instantiates" and _facts(ctor) == {"qualifier": "os"}
    assert _facts(_stub(edges, "join"))["qualifier"] == "os.path"
    assert _stub(edges, "join").dst == "python:os.path:0-0:join:unresolved"
    assert _facts(_stub(edges, "absent"))["qualifier"] == "mod"
    assert _facts(_stub(edges, "get"))["qualifier"] == "environ"
    assert _facts(_stub(edges, "missing"))["receiver_type_hint"] == "Base"
    assert _facts(_stub(edges, "anything")) == {"call_construct": "method"}
    assert _stub(edges, "len").dst == "python:builtins:0-0:len:unresolved"
    unknown = _stub(edges, "unknown_name")
    assert unknown.dst_ref is not None and unknown.dst_ref.module_path == "external"
    assert _facts(_stub(edges, "absent_cls"))["qualifier"] == "Base"
    assert _facts(_stub(edges, "nothing"))["qualifier"] == "lib.mod"


# --- base classes ----------------------------------------------------------------------


def _extends(result, child: str) -> list[str]:
    return [
        e.dst for e in result.edges
        if e.edge_type == "extends" and e.src.endswith(f":{child}:class")
    ]


def test_a_base_is_the_class_python_binds_never_a_namesake(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/config.py": "class Config: pass\nclass Shared: pass\n",
        "pkg/star.py": "class Starred: pass\n",
        "pkg/star2.py": "class Twice: pass\n",
        "pkg/star3.py": "class Twice: pass\n",
        "other/config.py": "class Lonely: pass\nclass Shared: pass\n",
        "tests/conftest.py": (
            "from pkg.config import Config as BaseConfig\nfrom pkg.star import *\n"
            "from pkg.star2 import *\nfrom pkg.star3 import *\nfrom pkg.config import Missing\n"
            "class Config(BaseConfig): pass\n"
            "class A(Lonely): pass\n"
            "class B(Starred): pass\n"
            "class D(Twice): pass\n"
            "class E(Missing): pass\n"
            "class Local: pass\nclass F(Local): pass\n"
        ),
    })
    assert [d.split(":")[1] for d in _extends(result, "Config")] == [str(tmp_path / "pkg/config.py")]
    # One class of that name in the repository is not the base of a file that does not bind it.
    assert _extends(result, "A") == ["python:external:0-0:Lonely:unresolved"]
    assert [d.split(":")[1] for d in _extends(result, "B")] == [str(tmp_path / "pkg/star.py")]
    assert _extends(result, "D") == ["python:external:0-0:Twice:unresolved"]
    assert _extends(result, "E") == []
    assert [d.split(":")[-2] for d in _extends(result, "F")] == ["Local"]


# --- end to end, with a namesake beside each target -------------------------------------


def _map(root: Path, files: dict[str, str]) -> tuple[dict[str, dict], list[dict]]:
    _write(root / "repo", files)
    out = root / "out.json"
    run_behavior_map(repo_root=root / "repo", out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    return {n["id"]: n for n in data["nodes"]}, data["edges"]


def _resolved(nodes: dict[str, dict], edges: list[dict], line: int, path: str = "main.py") -> set[tuple]:
    """(target's path, target's name, mark) of each resolved call of ``path`` on ``line``."""
    return {
        (nodes[e["dst"]]["path"], nodes[e["dst"]]["name"], (e.get("meta") or {}).get("resolved_by"))
        for e in edges
        if e["type"] in ("calls", "instantiates") and e.get("is_resolved")
        and nodes.get(e["src"], {}).get("path") == path and e["line"] == line
    }


_NAMESAKES = {
    "pkg/__init__.py": "from .impl import Conn\nfrom .impl import *\n",
    "pkg/impl.py": (
        "__all__ = ['get', 'Conn']\n"
        "class Base:\n    def query(self): pass\n    def __init__(self): pass\n"
        "class Conn(Base):\n    def __init__(self):\n        super().__init__()\n"
        "def get(): pass\n"
    ),
    "other/__init__.py": "",
    "other/impl.py": (
        "class Conn:\n    def query(self): pass\n    def __init__(self): pass\n"
        "def get(): pass\ndef helper(): pass\ndef dumps(x): pass\n"
    ),
    "other/json.py": "def dumps(x): pass\n",
}


def test_calls_reach_what_the_file_binds_and_not_a_namesake(tmp_path: Path) -> None:
    nodes, edges = _map(tmp_path, {
        **_NAMESAKES,
        "main.py": (
            "import pkg\nimport json\nfrom pkg import Conn\n"
            "def helper(): pass\n"
            "def run(c: Conn, x):\n"
            "    pkg.get()\n"            # 6: through the package's star re-export
            "    c.query()\n"            # 7: typed receiver, inherited from Base
            "    helper()\n"             # 8: the caller's own module
            "    x.query()\n"            # 9: untyped receiver
            "    json.dumps(x)\n"        # 10: a library call the tree also declares
            "    Conn()\n"               # 11: a construction through the import
        ),
    })
    impl = "pkg/impl.py"
    assert _resolved(nodes, edges, 6) == {(impl, "get", "import")}
    assert _resolved(nodes, edges, 7) == {(impl, "Base.query", "receiver_type")}
    assert _resolved(nodes, edges, 8) == {("main.py", "helper", "same_file")}
    assert _resolved(nodes, edges, 9) == set()
    assert _resolved(nodes, edges, 10) == set()
    assert _resolved(nodes, edges, 11) == {(impl, "Conn", "import")}
    # super().__init__() reaches the parent's, not another class's __init__.
    assert _resolved(nodes, edges, 7, impl) == {(impl, "Base.__init__", "own_type")}


def test_a_later_library_import_of_a_name_leaves_it_out_of_the_table(tmp_path: Path) -> None:
    """The table follows the analyzer's own maps: a function-local library
    import made after a module-level in-tree import of the same name is the
    binding the analyzer's stub reports, and the linker must not bind that
    stub to the in-tree function."""
    nodes, edges = _map(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/taxonomy.py": "def get_language(p): pass\n",
        "main.py": (
            "from pkg.taxonomy import get_language\n"
            "def parser(name):\n"
            "    from tree_sitter_language_pack import get_language\n"
            "    return get_language(name)\n"
        ),
    })
    assert _resolved(nodes, edges, 4) == set()



def test_a_module_alias_a_function_rebinds_leaves_the_table(tmp_path: Path) -> None:
    """A plain ``import ... as t`` that one function rebinds to a library is a
    name of two meanings in the file: the file-wide table holds neither, so
    the call in that function is not bound to the in-tree module's function."""
    nodes, edges = _map(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/taxonomy.py": "def get_language(p): pass\n",
        "main.py": (
            "import pkg.taxonomy as t\n"
            "def parser(name):\n"
            "    import tree_sitter_language_pack as t\n"
            "    return t.get_language(name)\n"
        ),
    })
    assert _resolved(nodes, edges, 4) == set()

def test_pytests_configured_pythonpath_is_on_a_test_files_path(tmp_path: Path) -> None:
    modules = _modules(tmp_path, {
        "pkg/tests/__init__.py": "",
        "pkg/tests/helpers.py": "def h(): pass\n",
        "pkg/tests/test_a.py": "from helpers import h\n",
        "pkg/tests/sub/__init__.py": "",
        "pkg/tests/sub/test_b.py": "",
        "pkg/lib.py": "",
        "recorded/shapes/__init__.py": "",
    })
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\npythonpath = "recorded"\n'
    )
    (tmp_path / "pkg" / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\npythonpath = ["tests", 3]\n'
    )
    test_file = tmp_path / "pkg/tests/sub/test_b.py"
    assert modules.file_for("helpers", test_file) == tmp_path / "pkg/tests/helpers.py"
    # A second test file of a directory already read reads the same settings.
    assert modules.file_for("helpers", tmp_path / "pkg/tests/test_a.py") == tmp_path / "pkg/tests/helpers.py"
    assert modules.file_for("shapes", test_file) == tmp_path / "recorded/shapes/__init__.py"
    # The settings put a directory on a TEST run's path, not on a library module's.
    assert modules.file_for("helpers", tmp_path / "pkg/lib.py") is None


def test_super_naming_another_class_says_nothing_of_the_enclosing_one(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "main.py": (
            "class Other: pass\n"
            "class C(Other):\n"
            "    def m(self):\n"
            "        super(Other, self).go()\n"
        ),
    })
    stub = _stub(_edges(result, "main.py"), "go")
    assert "super_receiver" not in _facts(stub) and "enclosing_class" not in _facts(stub)


def test_a_reference_in_place_of_a_stub_still_carries_the_calls_mode(tmp_path: Path) -> None:
    """Every stub now carries meta (its ``callee_name``); the one edge of a call
    that may come with none is the ``references`` edge to an in-tree module
    constant used as the receiver (WI-hotug), and the call's literal mode is
    stamped on it all the same."""
    result = _analyze(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/paths.py": "LOG = make()\n",
        "main.py": "from pkg.paths import LOG\ndef run():\n    LOG.open(mode='w')\n",
    })
    (ref,) = [e for e in result.edges if e.edge_type == "references" and e.line == 3]
    assert (ref.meta or {}).get("io_mode") == "w"


# --- sys.path entries a file adds itself ----------------------------------------------

_LEDGER_TREE = {
    "scripts/lib/ledger.py": "def run(): pass\n",
    "tools/lib/ledger.py": "def run(): pass\n",          # a namesake: a suffix match is tied
}


@pytest.mark.parametrize(("caller", "head"), [
    ("scripts/a.py", "from pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parent / 'lib'))"),
    ("scripts/a.py", "import pathlib\nsys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / 'lib'))"),
    ("scripts/a.py", "from pathlib import Path\nsys.path.insert(0, Path(__file__).absolute().parent / 'lib')"),
    ("tests/test_a.py", "from pathlib import Path\nsys.path.insert(0, str(Path(__file__).parent.parent / 'scripts' / 'lib'))"),
    ("tests/test_a.py", "from pathlib import Path\nsys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts/lib'))"),
    ("scripts/a.py", "import os\nsys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lib'))"),
    ("scripts/lib/a.py", "import os\nsys.path.insert(0, os.path.dirname(__file__))"),
    ("tests/test_a.py", (
        "from pathlib import Path\nREPO_ROOT = Path(__file__).resolve().parent.parent\n"
        "sys.path.insert(0, str(REPO_ROOT / 'scripts' / 'lib'))"
    )),
    ("tests/test_a.py", (
        "from pathlib import Path\nROOT = Path(__file__).resolve().parent.parent\n"
        "_src = ROOT / 'scripts/lib'\nif True:\n    sys.path.insert(0, str(_src))"
    )),
])
def test_a_directory_the_file_puts_on_its_path_names_its_imports(
    tmp_path: Path, caller: str, head: str,
) -> None:
    result = _analyze(tmp_path, {
        **_LEDGER_TREE,
        caller: f"import sys\n{head}\nfrom ledger import run\ndef go():\n    run()\n",
    })
    edges = _edges(result, caller)
    (target,) = [e.dst for e in edges if e.is_resolved and e.resolved_by == "import"]
    assert "/scripts/lib/ledger.py:" in target


@pytest.mark.parametrize("head", [
    "def setup():\n    sys.path.insert(0, str(Path(__file__).parent / 'lib'))",       # runs only if called
    "LIB = Path(__file__).parent / 'lib'\nLIB = LIB\nsys.path.insert(0, str(LIB))",  # assigned twice
    "sys.path.insert(0, str(find_lib()))",                                        # a call it cannot evaluate
    "sys.path.insert(0, 'scripts/lib')",                                          # the working directory's
    "sys.path.insert(position, str(Path(__file__).parent / 'lib'))",              # position not a constant
    "sys.path.insert(0, '/elsewhere/lib')",                                       # outside the tree
])
def test_an_insert_the_evaluator_cannot_read_binds_nothing(tmp_path: Path, head: str) -> None:
    result = _analyze(tmp_path, {
        **_LEDGER_TREE,
        "scripts/a.py": (
            f"import sys\nfrom pathlib import Path\nposition = 0\n{head}\n"
            "from ledger import run\ndef go():\n    run()\n"
        ),
    })
    assert not [e for e in _edges(result, "scripts/a.py") if e.is_resolved]


def test_the_first_entry_holding_a_module_is_the_one_python_takes(tmp_path: Path) -> None:
    files = {
        "scripts/lib/ledger.py": "def run(): pass\n",
        "scripts/ledger.py": "def run(): pass\n",
        "ledger.py": "def run(): pass\n",
        "scripts/first.py": (
            "import sys\nfrom pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).parent / 'lib'))\n"
            "from ledger import run\ndef go():\n    run()\n"
            "if __name__ == '__main__':\n    go()\n"
        ),
        "scripts/last.py": (
            "import sys\nfrom pathlib import Path\n"
            "sys.path.append(str(Path(__file__).parent / 'lib'))\n"
            "from ledger import run\ndef go():\n    run()\n"
            "if __name__ == '__main__':\n    go()\n"
        ),
    }
    result = _analyze(tmp_path, files)
    # insert(0, lib) comes before the script's own directory.
    (first,) = [
        e.dst for e in _edges(result, "scripts/first.py")
        if e.is_resolved and e.resolved_by == "import"
    ]
    assert "/scripts/lib/ledger.py:" in first
    # append(lib) comes after it: the script's own directory answers.
    (last,) = [
        e.dst for e in _edges(result, "scripts/last.py")
        if e.is_resolved and e.resolved_by == "import"
    ]
    assert "/scripts/ledger.py:" in last


def test_a_files_path_entries_are_its_own_not_those_of_what_it_imports(tmp_path: Path) -> None:
    files = {
        "scripts/vendor/ledger.py": "def run(): pass\n",
        "tools/vendor/ledger.py": "def run(): pass\n",       # a namesake: a suffix match is tied
        "scripts/lib/helper.py": "from ledger import run\ndef h():\n    run()\n",
        "scripts/a.py": (
            "import sys\nfrom pathlib import Path\n"
            "sys.path.insert(0, str(Path(__file__).parent / 'lib'))\n"
            "sys.path.insert(0, str(Path(__file__).parent / 'vendor'))\n"
            "from helper import h\nfrom ledger import run\ndef go():\n    h()\n    run()\n"
        ),
    }
    result = _analyze(tmp_path, files)
    assert len([e for e in _edges(result, "scripts/a.py") if e.is_resolved]) == 2
    # helper.py is not a script and adds nothing: ``ledger`` names no file
    # from it. (``vendor`` is no directory above helper.py: a ledger.py beside
    # or above it would be its neighbour, ``_ModuleFiles`` rule 5.)
    assert not [e for e in _edges(result, "scripts/lib/helper.py") if e.is_resolved]


def test_the_evaluator_counts_what_it_does_not_read(tmp_path: Path) -> None:
    from hypergumbo_lang_mainstream.py import _sys_path_edits

    source = (
        "import sys, os\nfrom pathlib import Path\nfrom x import spec\n"
        "sys.path.insert(0, spec['src'])\n"
        "sys.path.insert(n, '/a')\n"
        "sys.path.append()\n"
        "A = Path(__file__)\nA = A.parent\nsys.path.insert(0, str(A))\n"
        "sys.path.insert(0, 'rel')\n"
        "sys.path.insert(0, '/nowhere')\n"
        "sys.path.insert(0, Path(__file__).parents[99])\n"
        "sys.path.insert(0, os.fspath(Path(__file__).parent))\n"
        "sys.path.insert(0, os.path.normpath(os.path.dirname(__file__)))\n"
        "sys.path.insert(0, 'a' / 'b')\n"
        "sys.path.insert(0, Path(__file__).parent.resolve(strict=True))\n"
        "sys.path.insert(0, os.path.join())\n"
        "get_sys().path.append('/q')\n"
        "x = [sys.path.insert(0, '/q')]\n"
        "class C:\n    sys.path.append('/q')\n"
        "try:\n    pass\nexcept ImportError:\n    sys.path.append(os.path.dirname(__file__))\n"
    )
    tree = ast.parse(source)
    counts: Counter[str] = Counter()
    py_file = tmp_path / "pkg" / "mod.py"
    edits = _sys_path_edits(
        tree, py_file, tmp_path, {"Path": ("pathlib", "Path"), "spec": ("x", "spec")},
        {"sys": "sys", "os": "os"}, counts,
    )
    assert [(e.position, e.directory) for e in edits] == [
        (0, tmp_path / "pkg"), (0, tmp_path / "pkg"), (None, tmp_path / "pkg"),
    ]
    assert counts == Counter({
        "not a static path expression": 6,
        "position not an integer constant": 1,
        "a name assigned more than once": 1,
        "a relative string (the working directory's)": 1,
        "outside the tree": 1,
        "in a function or class body, or inside an expression": 2,
    })
