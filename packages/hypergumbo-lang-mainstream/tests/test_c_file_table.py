# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/c.py
"""The table a C file hands the shared linkers, and what it is for (ADR-0064).

In a tree that holds C++ files the C++ analyzer owns every header
(``header_owner``), so the ``static inline`` functions of a header are C++
symbols and the C analyzer, which binds a call by C's own rule over the C
files, cannot see them: a C call to one was an unresolved edge (about 400
right edges on zstd). Each C file now hands over a table of FILES: every
repository file its includes reach, brought in wholesale, as ``#include`` is
textual. The shared linker binds a call the analyzer left open to the ONE
function of the name in those files, C or C++ (one language for calls).

The first part pins the table; the second runs the whole pipeline on a tree
with a C++ file, a namesake header sorting first and last.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.import_scope import MODULES_ARE_FILES
from hypergumbo_lang_mainstream.c import analyze_c


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_the_table_lists_every_file_the_includes_reach(tmp_path: Path) -> None:
    result = analyze_c(_write(tmp_path, {
        "inc/deep.h": "static inline int deep(void) { return 1; }\n",
        "inc/util.h": '#include "deep.h"\nstatic inline int util(void) { return deep(); }\n',
        "inc/unused.h": "static inline int unused(void) { return 0; }\n",
        "src/a.c": '#include "../inc/util.h"\n#include <stdio.h>\nint run(void) { return util(); }\n',
        "src/alone.c": "int alone(void) { return 0; }\n",
    }))
    table = result.import_scopes["src/a.c"]
    assert table.module_kind == MODULES_ARE_FILES
    # Repository-relative, in the order reached, the transitive ones too; a
    # system header names no file of the tree.
    assert table.wildcard_modules == ("inc/util.h", "inc/deep.h")
    assert result.import_scopes["inc/util.h"].wildcard_modules == ("inc/deep.h",)
    # A file that includes nothing of the tree hands over an empty table.
    assert result.import_scopes["src/alone.c"].wildcard_modules == ()
    assert result.import_scopes["src/alone.c"].module_kind == MODULES_ARE_FILES
    # The name step stays off for C: the table screens no library names.
    assert table.library_names_screened is False


def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = _write(tmp_path / "repo", files)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _calls_from(data: dict[str, Any], caller: str, path: str) -> list[tuple[str, str, Any, list[str]]]:
    """(target path, target name, mark, origin) of each resolved call from ``caller`` of ``path``."""
    nodes = {n["id"]: n for n in data["nodes"]}
    src = next(n["id"] for n in data["nodes"] if n["name"] == caller and n["path"] == path)
    out = []
    for e in data["edges"]:
        if e["src"] == src and e["type"] == "calls" and e.get("is_resolved") and e["dst"] in nodes:
            target = nodes[e["dst"]]
            out.append((target["path"], target["name"], (e.get("meta") or {}).get("resolved_by"), e["origin"]))
    return sorted(out)


@pytest.mark.parametrize("namesake_dir", ["aaa", "zzz"])
def test_a_c_call_reaches_the_inline_function_of_a_header_in_a_tree_with_cpp(
    tmp_path: Path, namesake_dir: str,
) -> None:
    inline = "static inline int helper(int x) { return x; }\n"
    data = _map(tmp_path, {
        "lib/util.h": inline,
        f"{namesake_dir}/other.h": inline,
        "lib/a.c": '#include "util.h"\nint own(int x) { return x; }\nint run(int x) { return helper(x) + own(x); }\n',
        "lib/tied.c": f'#include "util.h"\n#include "../{namesake_dir}/other.h"\nint tied(int x) {{ return helper(x); }}\n',
        "lib/none.c": "int none(int x) { return helper(x); }\n",
        "tool/main.cpp": "int main() { return 0; }\n",
    })
    # The headers are the C++ analyzer's here.
    owner = {
        n["path"]: n["language"] for n in data["nodes"]
        if n["name"] == "helper" and n["kind"] == "function"
    }
    assert owner == {"lib/util.h": "cpp", f"{namesake_dir}/other.h": "cpp"}
    assert _calls_from(data, "run", "lib/a.c") == [
        ("lib/a.c", "own", "same_file", ["c"]),
        ("lib/util.h", "helper", "import", ["inherited-calls-linker"]),
    ]
    # Two reached files define the name: which one the build takes is not in the source.
    assert _calls_from(data, "tied", "lib/tied.c") == []
    # No include reaches a definition: the table does not bind by name.
    assert _calls_from(data, "none", "lib/none.c") == []


def test_a_tree_of_c_alone_binds_the_header_function_in_the_analyzer_as_before(tmp_path: Path) -> None:
    data = _map(tmp_path, {
        "lib/util.h": "static inline int helper(int x) { return x; }\n",
        "lib/a.c": '#include "util.h"\nint run(int x) { return helper(x); }\n',
    })
    assert _calls_from(data, "run", "lib/a.c") == [("lib/util.h", "helper", "import", ["c"])]
