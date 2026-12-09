# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/ir.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/c.py
"""One library function is one external node, whatever its callers include (INV-mujov, C4).

Run on the real c and cpp analyzers. Three C++ files call ``fopen`` under three
include lists; three C files call ``read``, two under ``<unistd.h>`` and one
under a project header that declares its own ``read``. Before ruling C4 each
include list minted its own external node (three ``fopen`` ids, three ``read``
ids). Now:

* each name is ONE external node, ``{lang}:external:0-0:{name}``;
* each call edge still carries its own file's headers on ``dst_ref``;
* io-boundaries classifies each CALL exactly as before: the two ``<unistd.h>``
  reads are ``unistd.read``, the project-declared one is not libc's and stays
  an ``external_potential`` call into ``proj.h``, and each ``fopen`` is
  ``stdio.fopen``;
* a function the tree defines (``helper``) is untouched: its calls resolve to
  its definition and no external stands in for it.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.module_sets import expand_module_slot, register_module_sets

_FILES = {
    "cc/a.cpp": '#include <cstdio>\nvoid a(void) { fopen("x", "r"); }\n',
    "cc/b.cpp": '#include <cstdio>\n#include <cstring>\nvoid b(void) { fopen("y", "r"); }\n',
    "cc/c.cpp": (
        "#include <cstdio>\n#include <cstdlib>\n#include <cstring>\n"
        'void c(void) { fopen("z", "r"); }\n'
    ),
    "c/sys.c": (
        "#include <unistd.h>\n#include <stdio.h>\n"
        "int from_sys(int fd, char *b) { return (int)read(fd, b, 8); }\n"
    ),
    "c/sys2.c": "#include <unistd.h>\nint also_sys(int fd, char *b) { return (int)read(fd, b, 1); }\n",
    "c/proj.h": "int read(int which);\n",
    "c/proj.c": '#include "proj.h"\nint from_proj(void) { return read(3); }\n',
    "c/own.c": "#include <stdio.h>\nint helper(int x) { return x + 1; }\nint use_helper(void) { return helper(2); }\n",
    "c/own2.c": "#include <string.h>\nint helper(int x);\nint use_helper2(void) { return helper(3); }\n",
}


def _main(argv: list[str], cache: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        main(argv)
    return buf.getvalue()


@pytest.fixture(scope="module")
def mapped(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, Any], dict[str, Any]]:
    root = tmp_path_factory.mktemp("c4")
    repo = root / "repo"
    for rel, text in _FILES.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    out = root / "map.json"
    with pytest.MonkeyPatch.context() as mp:
        _main(["run", str(repo), "--out", str(out), "--no-sketch-fan-out",
               "--no-handler-slices"], root / "cache", mp)
        behavior = json.loads(out.read_text())
        io_out = json.loads(_main(
            ["io-boundaries", str(repo), "--input", str(out), "--format", "json"],
            root / "cache", mp,
        ))
    register_module_sets(behavior.get("module_sets") or {})
    return behavior, io_out


def _externals(behavior: dict[str, Any], lang: str, name: str) -> list[str]:
    return [n["id"] for n in behavior["nodes"]
            if n["kind"] == "external_symbol" and n["language"] == lang and n["name"] == name]


def _calls_to(behavior: dict[str, Any], dst: str) -> dict[str, dict[str, Any]]:
    """Caller file -> the call edge into ``dst``."""
    return {e["src"].split(":")[1]: e for e in behavior["edges"]
            if e["type"] == "calls" and e["dst"] == dst}


def test_one_external_per_name(mapped: tuple[dict[str, Any], dict[str, Any]]) -> None:
    behavior, _ = mapped
    assert _externals(behavior, "cpp", "fopen") == ["cpp:external:0-0:fopen:external_symbol"]
    assert _externals(behavior, "c", "read") == ["c:external:0-0:read:external_symbol"]


def test_each_call_keeps_its_files_headers(mapped: tuple[dict[str, Any], dict[str, Any]]) -> None:
    behavior, _ = mapped
    fopen = _calls_to(behavior, "cpp:external:0-0:fopen:external_symbol")
    headers = {f: expand_module_slot(e["dst_ref"]["module_path"]).split(",")
               for f, e in fopen.items()}
    assert headers == {
        "cc/a.cpp": ["cstdio"],
        "cc/b.cpp": ["cstdio", "cstring"],
        "cc/c.cpp": ["cstdio", "cstdlib", "cstring"],
    }
    read = _calls_to(behavior, "c:external:0-0:read:external_symbol")
    assert {f: e["dst_ref"]["module_path"] for f, e in read.items()
            if f != "c/sys.c"} == {"c/sys2.c": "unistd.h", "c/proj.c": "proj.h"}
    assert expand_module_slot(read["c/sys.c"]["dst_ref"]["module_path"]).split(",") == [
        "unistd.h", "stdio.h",
    ]


def test_each_call_is_classified_as_before(mapped: tuple[dict[str, Any], dict[str, Any]]) -> None:
    _, io_out = mapped
    chains = sorted(
        (b, c["primitive"], c["io_edge_src"].split(":")[1])
        for b, v in io_out["boundaries"].items() for c in v["chains"]
    )
    assert chains == [
        ("external_potential", "proj.h.read", "c/proj.c"),
        ("fs_read", "stdio.fopen", "cc/a.cpp"),
        ("fs_read", "stdio.fopen", "cc/b.cpp"),
        ("fs_read", "stdio.fopen", "cc/c.cpp"),
        ("fs_read", "unistd.read", "c/sys.c"),
        ("fs_read", "unistd.read", "c/sys2.c"),
    ]
    # The project header is what the untraced call names, not the sentinel,
    # and it is the repository's own: verify-claims' first-party predicate
    # (``is_first_party_module``) says so, and io-boundaries lists it apart.
    assert io_out["untraced_modules"]["first_party"] == ["proj.h"]
    assert io_out["untraced_modules"]["unknown"] == []


def test_a_defined_function_is_untouched(mapped: tuple[dict[str, Any], dict[str, Any]]) -> None:
    behavior, _ = mapped
    assert _externals(behavior, "c", "helper") == []
    (defined,) = [n for n in behavior["nodes"] if n["name"] == "helper"]
    assert defined["id"] == "c:c/own.c:2-2:helper:function"
    callers = sorted(e["src"] for e in behavior["edges"]
                     if e["type"] == "calls" and e["dst"] == defined["id"])
    assert callers == ["c:c/own.c:3-3:use_helper:function",
                       "c:c/own2.c:3-3:use_helper2:function"]
