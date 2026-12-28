# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/metrics.py
"""A Go module that commits its ``vendor/`` tree: its calls are counted, and
the survey says how many of them are made in the vendored files.

The built-in analyzer reads a committed ``vendor/`` tree as part of the
repository (supply-chain tier 3), so the calls made INSIDE vendored files are
call edges of the map like any other, and a type backend that indexes only
the module's own packages answers none of them. ``metrics.call_resolution``
keeps them in ``edges`` and ``unknown`` and says, for a language that has
any, how many they are (``in_dependency_files``,
``unknown_in_dependency_files``): a reader can then tell a project whose own
calls are hard to place from one that vendors a great deal.

Run through the whole pipeline on a real tree with a ``vendor/`` directory,
committed to git (an uncommitted one is an installed dependency, which
discovery leaves out).
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map

FILES = {
    "go.mod": "module example.com/app\n\ngo 1.21\n\nrequire example.com/dep v1.0.0\n",
    "main.go": """\
package main

import "example.com/dep"

func helper() {}

func main() {
	helper()
	dep.Run()
}
""",
    "vendor/modules.txt": "# example.com/dep v1.0.0\n## explicit\nexample.com/dep\n",
    "vendor/example.com/dep/dep.go": """\
package dep

type worker struct{}

func (w *worker) step() {}

func make() *worker { return &worker{} }

func Run() {
	w := make()
	w.step()
	undeclared().Go()
}
""",
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(  # nosec B603 B607 - git on a tmp_path tree the test wrote
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",  # noqa: S607
         "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True)


def _survey(tmp_path: Path, *, commit: bool) -> dict[str, Any]:
    repo = tmp_path / "repo"
    for rel, text in FILES.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "init", "-q")
    if commit:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "a module that vendors its dependency")
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def test_the_calls_made_in_the_committed_vendor_tree_are_counted_and_said(tmp_path: Path) -> None:
    data = _survey(tmp_path, commit=True)
    tier = {n["id"]: (n.get("supply_chain") or {}).get("tier") for n in data["nodes"]}
    go_calls = [e for e in data["edges"]
                if e["type"] in ("calls", "instantiates") and e["src"].startswith("go:")]
    vendored = [e for e in go_calls if tier.get(e["src"]) == 3]
    assert vendored, "reach: the vendored file's calls are edges of the map"
    assert all("vendor/" in e["src"] for e in vendored)
    row = data["metrics"]["call_resolution"]["go"]
    assert row["edges"] == len(go_calls)
    assert row["in_dependency_files"] == len(vendored)
    unknown_vendored = [
        e for e in vendored
        if not e.get("is_resolved") and not (e.get("dst_ref") or {}).get("module_path")]
    assert row["unknown_in_dependency_files"] == len(unknown_vendored) > 0
    assert row["unknown_in_dependency_files"] <= row["unknown"]
    assert row["in_dependency_files"] < row["edges"], "the module's own calls are there too"


def test_an_uncommitted_vendor_tree_is_not_in_the_map_and_no_count_is_listed(
    tmp_path: Path,
) -> None:
    """Control: the two counts are listed only for a language that makes a
    call from a dependency file kept in the tree."""
    data = _survey(tmp_path, commit=False)
    assert not [n for n in data["nodes"] if "vendor/" in n.get("path", "")]
    row = data["metrics"]["call_resolution"]["go"]
    assert "in_dependency_files" not in row and "unknown_in_dependency_files" not in row
