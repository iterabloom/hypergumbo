# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every ``.h`` is analysed by exactly one of the C, C++ and ObjC analyzers.

WI-somod. ``find_objc_files`` took EVERY ``*.h`` in a repository, and the C or
C++ analyzer took them too, so each header was parsed by two grammars whatever
its dialect. About half the ``.h`` partial-parse rows WI-bulaz made visible were
one dialect's grammar failing on the other's file (AFNetworking: 29 C rows on
ObjC headers; crun: 8 ObjC rows on C headers, from which the ObjC analyzer
emitted nothing). WI-rizas had settled the same collision between C and C++,
with two rules that did not agree: C gave its headers away when the repo held
any ``.hpp``/``.hxx``, C++ took them only when it held a ``.cpp``/``.cc``/
``.cxx``, so a repo with ``.hpp`` and no C++ source left its ``.h`` files to
nobody but ObjC.

Each scenario checks the three analyzers' file finders together, so a header
that two of them claim, or none, fails.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.c import find_c_files
from hypergumbo_lang_mainstream.cpp import find_cpp_files
from hypergumbo_lang_mainstream.header_owner import classify_dot_h_file
from hypergumbo_lang_mainstream.objc import find_objc_files

_OBJC_HEADER = "#import <Foundation/Foundation.h>\n@interface V : NSObject\n@end\n"
_PLAIN_HEADER = "#ifndef X_H\n#define X_H\nint x(void);\n#endif\n"
_OBJC_SOURCE = '#import "V.h"\n@implementation V\n@end\n'


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


def _owners(root: Path) -> dict[str, list[str]]:
    """header -> the analyzers whose finder yields it."""
    finders = {"c": find_c_files, "cpp": find_cpp_files, "objc": find_objc_files}
    owners: dict[str, list[str]] = {}
    for lang, finder in finders.items():
        for path in finder(root):
            if path.suffix == ".h":
                owners.setdefault(path.relative_to(root).as_posix(), []).append(lang)
    return owners


def _all_headers(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*.h")}


@pytest.mark.parametrize(("files", "expected"), [
    pytest.param(
        {"a.c": "int x(void) { return 0; }\n", "a.h": _PLAIN_HEADER},
        {"a.h": ["c"]},
        id="c-only: the ObjC analyzer no longer takes C headers",
    ),
    pytest.param(
        {"V.m": _OBJC_SOURCE, "V.h": _OBJC_HEADER, "Macros.h": _PLAIN_HEADER},
        {"V.h": ["objc"], "Macros.h": ["c"]},
        id="objc-only: an unmarked header is C syntax, so C extracts it",
    ),
    pytest.param(
        {"x.c": "int x(void) { return 0; }\n", "x.h": _PLAIN_HEADER,
         "V.m": _OBJC_SOURCE, "V.h": _OBJC_HEADER},
        {"x.h": ["c"], "V.h": ["objc"]},
        id="c-and-objc: each header to its dialect",
    ),
    pytest.param(
        {"a.cpp": "int x() { return 0; }\n", "a.h": _PLAIN_HEADER,
         "Bridging-Header.h": '#import "a.h"\n'},
        {"a.h": ["cpp"], "Bridging-Header.h": ["objc"]},
        id="cpp-with-an-objc-bridging-header",
    ),
    pytest.param(
        {"lib.hpp": "namespace n { int x(); }\n", "a.h": _PLAIN_HEADER},
        {"a.h": ["cpp"]},
        id="hpp-only: the header C and C++ each left to the other",
    ),
    pytest.param(
        {"util.c": "int x(void) { return 0; }\n", "util.h": _PLAIN_HEADER,
         "V.m": _OBJC_SOURCE, "V.h": _OBJC_HEADER, "Bridge.mm": _OBJC_SOURCE,
         "Engine.h": "// the engine\nnamespace eng { class Core { public: int f(); }; }\n"},
        {"util.h": ["c"], "V.h": ["objc"], "Engine.h": ["cpp"]},
        id="objc-c-and-one-mm: a C header stays C's, a C++ one is C++'s",
    ),
    pytest.param(
        {"a.cpp": "int x() { return 0; }\n", "a.h": _PLAIN_HEADER, "B.mm": _OBJC_SOURCE},
        {"a.h": ["cpp"]},
        id="cpp-and-mm: a C++ source still takes every unmarked header",
    ),
])
def test_every_header_has_exactly_one_owner(
    tmp_path: Path, files: dict[str, str], expected: dict[str, list[str]],
) -> None:
    _write(tmp_path, files)
    owners = _owners(tmp_path)
    assert set(owners) == _all_headers(tmp_path)  # none is left to nobody
    assert owners == expected


@pytest.mark.parametrize("text", [
    "@interface A : NSObject\n@end\n",
    "@protocol P <NSObject>\n@end\n",
    "@class NSString;\n",
    "  @property (nonatomic) int n;\n",
    "#import <Foundation/Foundation.h>\n",
    '# import "x.h"\n',
    "#ifdef __OBJC__\n@class CAMetalLayer;\n#else\ntypedef void CAMetalLayer;\n#endif\n",
])
def test_an_objc_marker_makes_a_header_objc(tmp_path: Path, text: str) -> None:
    (tmp_path / "x.h").write_text(text)
    assert classify_dot_h_file(tmp_path / "x.h") == "objc"


@pytest.mark.parametrize("text", [
    _PLAIN_HEADER,
    "extern NSString * const RACChannelExamples;\n",  # ObjC types, C syntax
    "/* @interface in a comment */\n// #import <x>\nint y;\n",
    '#include <stdio.h>\n#pragma once\nconst char *s = "@interface";\n',
])
def test_c_syntax_is_not_objc(tmp_path: Path, text: str) -> None:
    (tmp_path / "x.h").write_text(text)
    assert classify_dot_h_file(tmp_path / "x.h") == "c_family"


def test_an_unreadable_header_is_c_family(tmp_path: Path) -> None:
    assert classify_dot_h_file(tmp_path / "missing.h") == "c_family"


def test_one_mm_keeps_the_c_calls_through_a_c_header(tmp_path: Path) -> None:
    """A lone ``.mm`` in an ObjC and C project: the C analyzer still owns
    ``util.h``, so its inline ``twice`` calls the C ``add`` and ``use``
    calls ``twice``, as without the ``.mm``."""
    from hypergumbo_lang_mainstream.c import analyze_c

    _write(tmp_path, {
        "util.h": "#ifndef U\n#define U\nint add(int a, int b);\n"
                  "static inline int twice(int a) { return add(a, a); }\n#endif\n",
        "util.c": '#include "util.h"\nint add(int a, int b) { return a + b; }\n'
                  "int use(void) { return twice(3); }\n",
        "main.m": '#include "util.h"\n@implementation App\n- (int)run { return add(1, 2); }\n@end\n',
        "bridge.mm": "@implementation Bridge\n- (void)go { }\n@end\n",
    })
    result = analyze_c(tmp_path)
    names = {s.id: s.name for s in result.symbols}
    calls = {(names.get(e.src), names.get(e.dst)) for e in result.edges if e.edge_type == "calls"}
    assert {("twice", "add"), ("use", "twice")} <= calls


def test_an_unreadable_header_goes_to_c_or_cpp(tmp_path: Path) -> None:
    from hypergumbo_lang_mainstream.header_owner import HeaderOwnership

    assert HeaderOwnership(tmp_path).owner(tmp_path / "missing.h") == "c"


_DISCOVERY_TREE = {
    "plain.h": _PLAIN_HEADER, "V.h": _OBJC_HEADER, "V.m": _OBJC_SOURCE,
    "Bridge.h": "#import <Foundation/Foundation.h>\nnamespace b { class K {}; }\n",
    "B.mm": _OBJC_SOURCE, "a.cpp": "int x() { return 0; }\n", "u.c": "int u(void) { return 0; }\n",
}


def _count_header_reads(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    from hypergumbo_lang_mainstream import header_owner

    reads: dict[str, int] = {}
    real = header_owner._read_head

    def counted(path: Path) -> bytes:
        reads[path.name] = reads.get(path.name, 0) + 1
        return real(path)

    monkeypatch.setattr(header_owner, "_read_head", counted)
    return reads


def test_a_run_reads_each_header_once_for_every_finder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under the run's FileIndex (every survey installs one), the C, C++ and
    ObjC finders and the ObjC analyzer's Objective-C++ test share one read of
    each header: the owner and whether it holds C++ are decided once."""
    from hypergumbo_core.discovery import FileIndex, set_file_index
    from hypergumbo_lang_mainstream.objc import _is_objcxx

    _write(tmp_path, _DISCOVERY_TREE)
    reads = _count_header_reads(monkeypatch)
    set_file_index(FileIndex.build(tmp_path))
    try:
        owners = _owners(tmp_path)
        for path in find_objc_files(tmp_path):
            _is_objcxx(path)
    finally:
        set_file_index(None)
    assert owners == {"plain.h": ["cpp"], "V.h": ["objc"], "Bridge.h": ["cpp", "objc"]}
    assert reads == {"plain.h": 1, "V.h": 1, "Bridge.h": 1}


def test_the_cpp_finder_reads_each_header_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With no index, one finder call still decides each header's owner and
    whether an ObjC one holds C++ from one read."""
    _write(tmp_path, _DISCOVERY_TREE)
    reads = _count_header_reads(monkeypatch)
    names = [p.name for p in find_cpp_files(tmp_path)]
    assert names.index("plain.h") < names.index("Bridge.h") < names.index("a.cpp")
    assert reads == {"plain.h": 1, "V.h": 1, "Bridge.h": 1}


def test_cpp_is_looked_for_only_where_it_decides_something(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In a repo with C++ files every unmarked header is C++'s whatever it
    holds: only an ObjC header is searched for C++ (is it Objective-C++?).
    In a repo whose only C++ is a ``.mm``, an unmarked header is searched
    too, as that decides between C and C++."""
    from hypergumbo_lang_mainstream import header_owner

    searched: list[int] = []
    real = header_owner.holds_cpp

    def counted(head: bytes) -> bool:
        searched.append(1)
        return real(head)

    monkeypatch.setattr(header_owner, "holds_cpp", counted)
    _write(tmp_path, _DISCOVERY_TREE)
    names = [p.name for p in find_cpp_files(tmp_path)]
    assert "plain.h" in names and "Bridge.h" in names
    assert len(searched) == 2  # V.h and Bridge.h, not plain.h
    (tmp_path / "a.cpp").unlink()
    searched.clear()
    assert [p.name for p in find_cpp_files(tmp_path)] == ["Bridge.h", "B.mm"]
    assert len(searched) == 3
