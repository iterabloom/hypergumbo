# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/go.py
"""A Go method call on a value whose type's package the calling file does not
import ends at the method.

``c := wrap.Make(); c.Do()``: ``Make`` returns a ``*dep.Client`` and the
calling file imports ``wrap`` only. Go needs no import to call a method, so
the file has no name for ``dep``; the analyzer carries the type across the
file boundary and spells it by its import path
(``example.com/app/dep.Client``). The file's table binds that path to the
package's directory, as it binds an import's name, so the shared call
resolution finds ``Client`` there.

Each reading test has a control beside it: a type of a library the tree does
not hold, a path nothing spelled, a file that does import the package.

Run through the whole pipeline: the binding of a receiver type is the shared
call resolution's, fed by the analyzer's import table.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_mainstream.go import GoModule, _GoTree, _GoTypeRef, _go_import_scope

GO_MOD = "module example.com/app\n\ngo 1.21\n"

MAIN = """\
package main

import "example.com/app/wrap"

func main() {
	c := wrap.Make()
	c.Do()
}

func inline() {
	wrap.Make().Do()
}

func field() {
	h := wrap.Hold()
	h.C.Do()
}

func library() {
	l := wrap.Lib()
	l.Go()
}
"""

WRAP = """\
package wrap

import (
	"example.com/app/dep"
	"example.com/lib"
)

type Holder struct {
	C *dep.Client
}

func Make() *dep.Client { return dep.New() }

func Lib() *lib.Thing { return nil }

func Hold() *Holder { return &Holder{} }
"""

DEP = """\
package dep

type Client struct{}

func New() *Client { return &Client{} }

func (c *Client) Do() {}
"""

#: A second ``Do`` in the tree: the bind is by the receiver's type, never by
#: the name alone.
OTHER = """\
package other

type Thing struct{}

func (t *Thing) Do() {}
"""

FILES = {"go.mod": GO_MOD, "main.go": MAIN, "wrap/wrap.go": WRAP, "dep/dep.go": DEP,
         "other/other.go": OTHER}

CLIENT_DO = "go:dep/dep.go:7-7:Client.Do:method"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # nosec B603 B607 - git on a tmp_path tree the test wrote
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",  # noqa: S607
         "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True)


def _survey(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = tmp_path / "repo"
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "a tree")
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _calls(data: dict[str, Any], src_file: str) -> dict[int, list[str]]:
    """line -> destinations of the call edges whose caller is in ``src_file``."""
    found: dict[int, list[str]] = {}
    for e in data["edges"]:
        if e["type"] == "calls" and e["src"].split(":")[1] == src_file:
            found.setdefault(e["line"], []).append(e["dst"])
    return found


def test_a_method_of_a_type_the_file_does_not_import_is_reached(tmp_path: Path) -> None:
    """The filed case: the value comes from a function of another package."""
    calls = _calls(_survey(tmp_path, FILES), "main.go")
    assert CLIENT_DO in calls[7]


def test_so_is_one_called_on_the_result_inline_and_on_a_field(tmp_path: Path) -> None:
    calls = _calls(_survey(tmp_path, FILES), "main.go")
    assert CLIENT_DO in calls[11]
    assert CLIENT_DO in calls[16]


def test_a_type_of_a_library_stays_a_stub_that_names_the_library(tmp_path: Path) -> None:
    """Control: ``wrap.Lib()`` returns ``*lib.Thing`` of a package the tree
    does not hold."""
    data = _survey(tmp_path, FILES)
    (edge,) = [e for e in data["edges"] if e["type"] == "calls" and e["line"] == 21
               and e["src"].split(":")[1] == "main.go"]
    assert edge["dst"] == "go:example.com/lib.Thing:0-0:Go:external_symbol"


def test_a_vendored_type_is_reached_the_same_way(tmp_path: Path) -> None:
    """A vendored package is imported by its own path, and spelled by it."""
    files = {
        "go.mod": GO_MOD + "\nrequire example.com/dep v1.0.0\n",
        "main.go": 'package main\n\nimport "example.com/app/wrap"\n\nfunc main() {\n'
                   "\tc := wrap.Make()\n\tc.Do()\n}\n",
        "wrap/wrap.go": 'package wrap\n\nimport "example.com/dep"\n\n'
                        "func Make() *dep.Client { return dep.New() }\n",
        "vendor/modules.txt": "# example.com/dep v1.0.0\n## explicit\nexample.com/dep\n",
        "vendor/example.com/dep/dep.go": DEP,
        "other/other.go": OTHER,
    }
    calls = _calls(_survey(tmp_path, files), "main.go")
    assert calls[7] == ["go:vendor/example.com/dep/dep.go:7-7:Client.Do:method"]


def test_a_file_that_imports_the_package_is_bound_through_its_import(tmp_path: Path) -> None:
    """Control: nothing is spelled by a path where the file has a name."""
    files = {**FILES, "main.go": (
        'package main\n\nimport (\n\t"example.com/app/dep"\n\t"example.com/app/wrap"\n)\n\n'
        "func main() {\n\tc := wrap.Make()\n\tc.Do()\n\t_ = dep.New\n}\n")}
    calls = _calls(_survey(tmp_path, files), "main.go")
    assert calls[10] == [CLIENT_DO]


# ── the table, directly ─────────────────────────────────────────


def _tree(**more: Any) -> _GoTree:
    return _GoTree(
        modules=(GoModule("example.com/m", "/r"),), root="/r",
        imports={"/r/app/app.go": {}},
        clauses={"/r/pkg/db": {"db"}, "/r/vendor/other.org/x": {"x"}}, **more)


def test_a_type_spelled_by_its_import_path_binds_that_path_in_the_file_s_table() -> None:
    tree = _tree()
    file = "/r/app/app.go"
    assert tree.spell(_GoTypeRef("/r/pkg/db", "Store", True), file) == "example.com/m/pkg/db.Store"
    assert tree.spell(_GoTypeRef("/r/vendor/other.org/x", "Plan", True), file) == "other.org/x.Plan"
    scope = _go_import_scope(file, [], tree)
    assert scope.namespace("example.com/m/pkg/db") == "pkg/db/"
    assert scope.namespace("other.org/x") == "vendor/other.org/x/"
    # Another file spelled nothing, and its table holds neither.
    other = _go_import_scope("/r/app/other.go", [], tree)
    assert other.namespace("example.com/m/pkg/db") is None


def test_a_library_s_type_and_a_type_the_file_can_name_are_recorded_nowhere() -> None:
    tree = _tree()
    tree.imports["/r/app/app.go"] = {"db": "example.com/m/pkg/db"}
    file = "/r/app/app.go"
    assert tree.spell(_GoTypeRef("/r/pkg/db", "Store", True), file) == "db.Store"
    assert tree.spell(_GoTypeRef("github.com/a/b", "T", False), file) == "github.com/a/b.T"
    assert tree.spell(_GoTypeRef("/r/app", "Local", True), file) == "Local"
    assert tree.spelled_by_path == {}


def test_a_spelled_directory_that_holds_no_package_of_the_analysis_is_not_bound() -> None:
    """Its files are all tests, or none was analysed: nothing to find there."""
    tree = _tree()
    tree.spelled_by_path["/r/app/app.go"] = {"example.com/m/empty": "/r/empty"}
    assert _go_import_scope("/r/app/app.go", [], tree).namespace("example.com/m/empty") is None


def test_an_import_s_name_is_not_replaced_by_a_spelled_path_of_the_same_text() -> None:
    """A module whose path is one word (``module db``) spells its root
    package ``db``, which an import of this file may already be called."""
    tree = _GoTree(
        modules=(GoModule("example.com/m", "/r"),), root="/r",
        imports={"/r/app/app.go": {"db": "example.com/m/pkg/db"}},
        clauses={"/r/pkg/db": {"db"}, "/r/elsewhere": {"db"}})
    tree.spelled_by_path["/r/app/app.go"] = {"db": "/r/elsewhere"}
    scope = _go_import_scope("/r/app/app.go", [("example.com/m/pkg/db", None)], tree)
    assert scope.namespace("db") == "pkg/db/"
