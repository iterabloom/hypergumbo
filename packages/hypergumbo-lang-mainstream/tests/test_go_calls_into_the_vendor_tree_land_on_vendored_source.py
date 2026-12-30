# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/go.py
"""A Go call into a package committed under ``vendor/`` ends at the vendored
source, not at a library stub.

A module that commits its dependencies holds each at ``vendor/<import path>``
under its own root, and Go builds from there. The vendored files are files of
the analysis (supply-chain tier 3), so the package an import names IS in the
tree, and a call into it is a call to a symbol of the map: from the module's
own code, and from one vendored package to another.

Each reading test has a control beside it: an import the vendor tree does not
hold, an uncommitted ``vendor/`` (which discovery leaves out), another
module's ``vendor/``, a tree with no ``go.mod``.

Run through the whole pipeline: the binding of a package-qualified call is
the shared call resolution's, fed by the analyzer's import table.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Optional

from hypergumbo_core.cli import run_behavior_map

GO_MOD = "module example.com/app\n\ngo 1.21\n\nrequire example.com/dep v1.0.0\n"

MAIN = """\
package main

import (
	"example.com/absent"
	"example.com/dep"
	renamed "example.com/dep/sub"
)

func main() {
	dep.Run()
	c := dep.New()
	c.Do()
	renamed.Leaf()
	absent.Go()
}

func declared() {
	var held dep.Client
	held.Do()
}
"""

DEP = """\
package dep

import "example.com/other"

type Client struct{}

func New() *Client { return &Client{} }

func (c *Client) Do() { other.Help() }

func Run() {}
"""

FILES = {
    "go.mod": GO_MOD,
    "main.go": MAIN,
    "vendor/modules.txt": "# example.com/dep v1.0.0\n## explicit\nexample.com/dep\n",
    "vendor/example.com/dep/dep.go": DEP,
    "vendor/example.com/dep/sub/sub.go": "package sub\n\nfunc Leaf() {}\n",
    "vendor/example.com/other/other.go": "package other\n\nfunc Help() {}\n",
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # nosec B603 B607 - git on a tmp_path tree the test wrote
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",  # noqa: S607
         "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True)


def _survey(tmp_path: Path, files: dict[str, str], *, commit: Optional[list[str]] = None) -> dict[str, Any]:
    """The map of a tree holding ``files``; ``commit`` names what is added to
    git (everything when ``None``)."""
    repo = tmp_path / "repo"
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "init", "-q")
    _git(repo, "add", *(commit if commit is not None else ["-A"]))
    _git(repo, "commit", "-q", "-m", "a tree")
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _calls(data: dict[str, Any], src_file: str) -> dict[int, str]:
    """line -> destination of each call edge whose caller is in ``src_file``."""
    return {
        e["line"]: e["dst"] for e in data["edges"]
        if e["type"] == "calls" and e["src"].split(":")[1] == src_file
    }


def test_calls_from_the_module_s_own_code_end_at_the_vendored_source(tmp_path: Path) -> None:
    calls = _calls(_survey(tmp_path, FILES), "main.go")
    dep = "go:vendor/example.com/dep/dep.go"
    assert calls[10] == f"{dep}:11-11:Run:function"
    assert calls[11] == f"{dep}:7-7:New:function"
    # A method of a vendored type: on a value a vendored function returns,
    # and on a variable declared of that type.
    assert calls[12] == f"{dep}:9-9:Client.Do:method"
    assert calls[19] == f"{dep}:9-9:Client.Do:method"
    # A subpackage, imported under another name.
    assert calls[13] == "go:vendor/example.com/dep/sub/sub.go:3-3:Leaf:function"


def test_a_call_from_one_vendored_package_to_another_ends_at_its_source(tmp_path: Path) -> None:
    calls = _calls(_survey(tmp_path, FILES), "vendor/example.com/dep/dep.go")
    assert calls[9] == "go:vendor/example.com/other/other.go:3-3:Help:function"


def test_an_import_the_vendor_tree_does_not_hold_stays_a_library_s(tmp_path: Path) -> None:
    """Control, in the same file as the calls that land."""
    calls = _calls(_survey(tmp_path, FILES), "main.go")
    assert calls[14].startswith("go:example.com/absent:0-0:Go:")


def test_a_vendor_tree_that_is_not_committed_is_not_read(tmp_path: Path) -> None:
    """An uncommitted ``vendor/`` is an installed dependency: discovery
    leaves it out, so the import names no package of the analysis."""
    data = _survey(tmp_path, FILES, commit=["go.mod", "main.go"])
    calls = _calls(data, "main.go")
    assert calls[10].startswith("go:example.com/dep:0-0:Run:")
    assert not [n for n in data["nodes"] if (n.get("path") or "").startswith("vendor/")]


def test_another_module_s_vendor_tree_is_not_asked(tmp_path: Path) -> None:
    """Two modules in one repository. ``tool`` vendors ``example.com/dep``;
    the root module imports it and vendors nothing: the root's import is a
    library's, the tool's lands in the tool's own ``vendor/``."""
    files = {
        "go.mod": GO_MOD,
        "main.go": 'package main\n\nimport "example.com/dep"\n\nfunc main() {\n\tdep.Run()\n}\n',
        "tool/go.mod": "module example.com/tool\n\ngo 1.21\n",
        "tool/tool.go": 'package tool\n\nimport "example.com/dep"\n\nfunc Use() {\n\tdep.Run()\n}\n',
        "tool/vendor/example.com/dep/dep.go": "package dep\n\nfunc Run() {}\n",
    }
    data = _survey(tmp_path, files)
    assert _calls(data, "main.go")[6].startswith("go:example.com/dep:0-0:Run:")
    assert _calls(data, "tool/tool.go")[6] == (
        "go:tool/vendor/example.com/dep/dep.go:3-3:Run:function")


def test_a_package_of_the_module_itself_is_not_looked_for_under_vendor(tmp_path: Path) -> None:
    """An import under the module's own path names the module's directory,
    whatever ``vendor/`` holds at the same path."""
    files = {
        "go.mod": GO_MOD,
        "main.go": 'package main\n\nimport "example.com/app/lib"\n\nfunc main() {\n\tlib.Own()\n}\n',
        "lib/lib.go": "package lib\n\nfunc Own() {}\n",
        "vendor/example.com/app/lib/lib.go": "package lib\n\nfunc Own() {}\n",
    }
    assert _calls(_survey(tmp_path, files), "main.go")[6] == "go:lib/lib.go:3-3:Own:function"


def test_a_tree_with_no_go_mod_reads_no_vendor_directory(tmp_path: Path) -> None:
    """With no ``go.mod`` there is no module root to hold a ``vendor/``."""
    files = {k: v for k, v in FILES.items() if k != "go.mod"}
    calls = _calls(_survey(tmp_path, files), "main.go")
    assert not calls[10].startswith("go:vendor/")


def _hint(data: dict[str, Any], src_file: str, line: int) -> Any:
    """The receiver type the analyzer's stub at that line stated. The stub is
    answered (the type is bound to its declaration), so it is read where an
    answered stub is kept."""
    (stub,) = [e for e in data["superseded_stubs"]["edges"] if e["type"] == "calls"
               and e["src"].split(":")[1] == src_file and e["line"] == line]
    return (stub.get("meta") or {}).get("receiver_type_hint")


def test_a_vendored_type_is_spelled_by_its_import_path_in_a_file_that_does_not_import_it(
    tmp_path: Path,
) -> None:
    """``wrap.Make()`` returns a ``*dep.Client``; ``main.go`` does not
    import ``dep``, so the type has no name there and is carried by its
    import path: ``example.com/dep``, the path code imports a vendored
    package by, not the module's path with ``vendor/`` in it. The same shape
    with a package of the module itself is the control."""
    def files(dep_import: str, dep_file: str) -> dict[str, str]:
        return {
            "go.mod": GO_MOD,
            "main.go": (
                'package main\n\nimport "example.com/app/wrap"\n\n'
                "func main() {\n\tc := wrap.Make()\n\tc.Do()\n}\n"),
            "wrap/wrap.go": (
                f'package wrap\n\nimport "{dep_import}"\n\n'
                "func Make() *dep.Client { return dep.New() }\n"),
            dep_file: (
                "package dep\n\ntype Client struct{}\n\n"
                "func New() *Client { return &Client{} }\n\nfunc (c *Client) Do() {}\n"),
        }

    vendored = _survey(tmp_path / "v", files("example.com/dep", "vendor/example.com/dep/dep.go"))
    own = _survey(tmp_path / "o", files("example.com/app/dep", "dep/dep.go"))
    assert _hint(vendored, "main.go", 7) == "example.com/dep.Client"
    assert _hint(own, "main.go", 7) == "example.com/app/dep.Client"
    # And the file's table binds that path, so the method is reached.
    assert _calls(vendored, "main.go")[7] == "go:vendor/example.com/dep/dep.go:7-7:Client.Do:method"
    assert _calls(own, "main.go")[7] == "go:dep/dep.go:7-7:Client.Do:method"
    # In both, the function that returns it is bound to its source.
    assert _calls(vendored, "wrap/wrap.go")[5] == "go:vendor/example.com/dep/dep.go:5-5:New:function"
    assert _calls(own, "wrap/wrap.go")[5] == "go:dep/dep.go:5-5:New:function"
