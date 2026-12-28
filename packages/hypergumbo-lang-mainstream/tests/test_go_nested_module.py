# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/go.py
"""Every ``go.mod`` of the tree names a module, wherever it sits (ADR-0064).

A repository whose one ``go.mod`` is below the root (``src/go.mod``) still
has a module. Reading the ROOT ``go.mod`` only would give it none: every
import would be left out of the file's table, and every call through an
import, and every receiver typed through one, would go unresolved.

Go's own rule: an import path is provided by the module whose path is its
longest prefix, and a directory belongs to the nearest ``go.mod`` above it.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_mainstream.go import (
    GoModule,
    _GoTree,
    _GoTypeRef,
    go_modules,
    _go_path_outside_module,
    analyze_go,
    parse_go_mod_dependencies,
)


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _log_and_app(prefix: str, module: str) -> dict[str, str]:
    """A package ``lib/log`` and a caller of it, under ``prefix``; a second
    ``Debugf`` in another directory, which a bind by name would tie with."""
    return {
        f"{prefix}go.mod": f"module {module}\n\ngo 1.22\n",
        f"{prefix}lib/log/log.go": "package log\n\nfunc Debugf(s string) {}\n",
        f"{prefix}other/log/log.go": "package log\n\nfunc Debugf(s string) {}\n",
        f"{prefix}app/app.go": (
            f'package app\n\nimport "{module}/lib/log"\n\n'
            'func Run() {\n\tlog.Debugf("x")\n}\n'
        ),
    }


@pytest.mark.parametrize("prefix", ["", "src/", "services/api/"])
def test_a_call_through_an_import_binds_wherever_the_go_mod_sits(tmp_path: Path, prefix: str) -> None:
    import json

    repo = _write(tmp_path / "repo", _log_and_app(prefix, "example.com/h/src"))
    out = tmp_path / "map.json"
    run_behavior_map(repo, out)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    calls = [
        e for e in data["edges"]
        if e["type"] == "calls" and nodes[e["src"]]["name"] == "Run"
        and not (e.get("meta") or {}).get("superseded_by")
    ]
    assert [(nodes[e["dst"]]["path"], e["meta"]["resolved_by"]) for e in calls if e["is_resolved"]] == [
        (f"{prefix}lib/log/log.go", "import"),
    ]


def test_the_file_table_names_a_directory_of_a_module_below_the_root(tmp_path: Path) -> None:
    repo = _write(tmp_path, _log_and_app("src/", "example.com/h/src"))
    result = analyze_go(repo)
    scope = result.import_scopes[str(repo / "src/app/app.go")]
    assert scope.namespace("log") == "src/lib/log/"


def test_every_go_mod_of_the_tree_is_a_module(tmp_path: Path) -> None:
    """Two modules side by side, and one nested in another. Longest path first:
    that is the order an import path is asked in."""
    repo = _write(tmp_path, {
        "go.mod": "module example.com/m\n",
        "tools/go.mod": "module example.com/m/tools\n",
        "third/go.mod": "// no module line\n",
        "a.go": "package m\n",
    })
    assert go_modules(repo) == (
        GoModule("example.com/m/tools", str(repo / "tools")),
        GoModule("example.com/m", str(repo)),
    )
    assert go_modules(_write(tmp_path / "none", {"a.go": "package a\n"})) == ()


def test_an_import_path_is_its_longest_module_prefix() -> None:
    tree = _GoTree(root="/r", modules=(
        GoModule("example.com/m/tools", "/r/tools"),
        GoModule("example.com/m", "/r"),
        GoModule("other.org/x", "/r/vendored/x"),
    ))
    assert tree.package_dir("example.com/m/pkg/db", "/r/main.go") == "/r/pkg/db"
    assert tree.package_dir("example.com/m/tools/gen", "/r/main.go") == "/r/tools/gen"
    assert tree.package_dir("example.com/m/tools", "/r/main.go") == "/r/tools"
    assert tree.package_dir("other.org/x/y", "/r/main.go") == "/r/vendored/x/y"
    assert tree.package_dir("example.com/mm/pkg", "/r/main.go") is None
    assert tree.package_dir("github.com/stretchr/testify", "/r/main.go") is None


def test_a_directory_under_a_nested_go_mod_is_not_the_outer_modules() -> None:
    """``/r/vendored/x`` holds its own ``go.mod``: Go leaves that directory
    out of ``example.com/m``, so the outer module's path does not reach it."""
    tree = _GoTree(root="/r", modules=(
        GoModule("example.com/m", "/r"),
        GoModule("other.org/x", "/r/vendored/x"),
    ))
    assert tree.package_dir("example.com/m/vendored/x/y", "/r/main.go") is None
    assert tree.package_dir("example.com/m/vendored", "/r/main.go") == "/r/vendored"


def test_a_type_the_file_cannot_name_is_spelled_by_its_own_modules_path() -> None:
    """The import path of a type's package is its own module's path and the
    directory below that module's ``go.mod``."""
    tree = _GoTree(root="/r", modules=(
        GoModule("example.com/m", "/r"),
        GoModule("other.org/x", "/r/vendored/x"),
    ), imports={"/r/app/app.go": {}})
    assert tree.spell(_GoTypeRef("/r/vendored/x/y", "Plan", True), "/r/app/app.go") == "other.org/x/y.Plan"
    assert tree.spell(_GoTypeRef("/r/vendored/x", "Plan", True), "/r/app/app.go") == "other.org/x.Plan"
    assert tree.spell(_GoTypeRef("/r/pkg/db", "Store", True), "/r/app/app.go") == (
        "example.com/m/pkg/db.Store"
    )


def test_a_path_is_outside_when_no_module_of_the_tree_holds_it() -> None:
    modules = ("example.com/a", "example.com/b")
    assert _go_path_outside_module("github.com/spf13/cobra", modules)
    assert not _go_path_outside_module("example.com/b/pkg", modules)
    assert not _go_path_outside_module("example.com/a", modules)
    assert _go_path_outside_module("example.com/ab", modules)
    assert not _go_path_outside_module("github.com/spf13/cobra", ())


def test_the_requirements_of_every_go_mod_classify_a_library(tmp_path: Path) -> None:
    """A dependency one module requires directly is a direct dependency of the
    tree, whatever another module's ``// indirect`` says."""
    repo = _write(tmp_path, {
        "a/go.mod": "module example.com/a\n\nrequire github.com/x/one v1.0.0\n",
        "b/go.mod": "module example.com/b\n\nrequire (\n\tgithub.com/x/one v1.0.0 // indirect\n\tgithub.com/x/two v1.0.0 // indirect\n)\n",
        "c/go.mod": "module example.com/c\n\nrequire github.com/x/two v1.0.0\n",
    })
    manifest = parse_go_mod_dependencies(repo)
    assert manifest.entries == {
        "github.com/x/one": {"direct": True}, "github.com/x/two": {"direct": True},
    }


def test_an_import_under_no_module_is_asked_of_the_importing_module_s_vendor_directory() -> None:
    """Go builds a dependency from ``vendor/<import path>`` under the root of
    the module that imports it. Each module's ``vendor/`` is its own: the
    nested module does not read the outer one's, nor the outer the nested."""
    tree = _GoTree(root="/r", modules=(
        GoModule("example.com/m/tools", "/r/tools"),
        GoModule("example.com/m", "/r"),
    ))
    tree.clauses["/r/vendor/other.org/x"] = {"x"}
    tree.clauses["/r/tools/vendor/third.org/y"] = {"y"}
    assert tree.package_dir("other.org/x", "/r/main.go") == "/r/vendor/other.org/x"
    assert tree.package_dir("other.org/x", "/r/pkg/deep/a.go") == "/r/vendor/other.org/x"
    # A vendored file importing another vendored package: the same module's.
    assert tree.package_dir("other.org/x", "/r/vendor/other.org/z/z.go") == "/r/vendor/other.org/x"
    assert tree.package_dir("third.org/y", "/r/tools/gen/gen.go") == "/r/tools/vendor/third.org/y"
    assert tree.package_dir("other.org/x", "/r/tools/gen/gen.go") is None
    assert tree.package_dir("third.org/y", "/r/main.go") is None
    # A directory that holds no Go file of the analysis names no package.
    assert tree.package_dir("other.org/absent", "/r/main.go") is None


def test_a_file_under_no_module_reads_no_vendor_directory() -> None:
    tree = _GoTree(root="/r", modules=(GoModule("example.com/t", "/r/tools"),))
    tree.clauses["/r/vendor/other.org/x"] = {"x"}
    assert tree.package_dir("other.org/x", "/r/main.go") is None
