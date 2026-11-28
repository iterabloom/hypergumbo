# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/c.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/include_closure.py
"""Which definition a C name means from a file: C's linkage rule (ADR-0064,
batch 5g).

c.py looked every name up in one table of the whole run keyed by name, the
first ``.c`` file read winning. On eight repositories all 33,730 resolved C
calls were marked ``name``; 733 of them went to ANOTHER file's function when
the caller's own file defines the name (redis' test modules, each its own
shared object; zstd's example programs), and 730 more were on a name several
files define and the caller's does not. The rule, in C's own order: the
file's own definition; the one definition in a file its includes reach; the
one definition another file can link to (a ``static`` of another ``.c`` file
is none); otherwise unresolved. Every fixture is run in both file orders.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.c import analyze_c

_ORDERS = [("a", "z"), ("z", "a")]


def _analyze(tmp_path: Path, files: dict[str, str]):
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return analyze_c(tmp_path)


def _edges(result, edge_type: str = "calls") -> dict[tuple[str, str], tuple[str, str | None]]:
    """``{(source file, target name): (target file or "unresolved", mark)}``."""
    by_id = {s.id: s for s in result.symbols}
    out: dict[tuple[str, str], tuple[str, str | None]] = {}
    for e in result.edges:
        if e.edge_type != edge_type:
            continue
        src = by_id.get(e.src)
        src_file = Path(src.path).name if src is not None else Path(e.src.split(":")[1]).name
        target = by_id.get(e.dst)
        name = target.name if target is not None else (e.meta or {}).get("callee_name", e.dst)
        out[(src_file, name)] = (
            Path(target.path).name if target is not None and e.is_resolved else "unresolved",
            (e.meta or {}).get("resolved_by"),
        )
    return out


@pytest.mark.parametrize("first, second", _ORDERS)
def test_two_programs_with_one_helper_name_each_call_their_own(tmp_path, first, second) -> None:
    program = "void helper(void) {}\nvoid run(void) { helper(); }\n"
    calls = _edges(_analyze(tmp_path, {f"{first}.c": program, f"{second}.c": program}))
    assert calls[(f"{first}.c", "helper")] == (f"{first}.c", "same_file")
    assert calls[(f"{second}.c", "helper")] == (f"{second}.c", "same_file")


@pytest.mark.parametrize("first, second", _ORDERS)
def test_a_name_two_other_files_define_is_unresolved(tmp_path, first, second) -> None:
    calls = _edges(_analyze(tmp_path, {
        f"{first}.c": "void helper(void) {}\n",
        f"{second}.c": "void helper(void) {}\n",
        "m.c": "void helper(void);\nvoid run(void) { helper(); }\n",
    }))
    assert calls[("m.c", "helper")] == ("unresolved", None)


@pytest.mark.parametrize("private, linked", _ORDERS)
def test_another_files_static_function_is_no_candidate(tmp_path, private, linked) -> None:
    """redis: ``mstime`` is server.c's; quicklist.c keeps a ``static`` copy
    for its own test. A third file's call can only be linked to the first."""
    calls = _edges(_analyze(tmp_path, {
        f"{private}.c": "static long now(void) { return 1; }\nlong mine(void) { return now(); }\n",
        f"{linked}.c": "long now(void) { return 2; }\n",
        "m.c": "long now(void);\nlong run(void) { return now(); }\n",
    }))
    assert calls[("m.c", "now")] == (f"{linked}.c", "name")
    assert calls[(f"{private}.c", "now")] == (f"{private}.c", "same_file")


def test_a_name_only_other_files_statics_hold_is_unresolved(tmp_path) -> None:
    calls = _edges(_analyze(tmp_path, {
        "a.c": "static long now(void) { return 1; }\n",
        "m.c": "long run(void) { return now(); }\n",
    }))
    assert calls[("m.c", "now")] == ("unresolved", None)


@pytest.mark.parametrize("seen, unseen", _ORDERS)
def test_the_definition_in_an_included_header_is_the_one_meant(tmp_path, seen, unseen) -> None:
    """Two headers each define a ``static inline`` of one name (zstd's mem.h
    and its vendored copies); the file includes one of them, through another
    header."""
    inline = "static inline int swap(int x) { return x; }\n"
    calls = _edges(_analyze(tmp_path, {
        f"{seen}/bits.h": inline,
        f"{unseen}/bits.h": inline,
        f"{seen}/api.h": '#include "bits.h"\n',
        "m.c": f'#include "{seen}/api.h"\nint run(void) {{ return swap(1); }}\n',
    }))
    by_id = _analyze(tmp_path, {}).symbols
    assert calls[("m.c", "swap")] == ("bits.h", "import")
    resolved = [s for s in by_id if s.name == "swap"]
    assert len(resolved) == 2


def test_the_included_headers_definition_is_found_by_its_directory(tmp_path) -> None:
    inline = "static inline int swap(int x) { return x; }\n"
    result = _analyze(tmp_path, {
        "a/bits.h": inline, "z/bits.h": inline,
        "m.c": '#include "z/bits.h"\nint run(void) { return swap(1); }\n',
    })
    by_id = {s.id: s for s in result.symbols}
    (edge,) = [e for e in result.edges if e.edge_type == "calls"]
    assert edge.is_resolved and Path(by_id[edge.dst].path).parent.name == "z"


def test_two_definitions_the_includes_both_reach_are_unresolved(tmp_path) -> None:
    """redis: ae.c includes ae_epoll.c or ae_kqueue.c under ``#ifdef``; both
    define ``aeApiPoll`` and the build picks."""
    backend = "static int poll_once(void) { return 0; }\n"
    calls = _edges(_analyze(tmp_path, {
        "ae_epoll.c": backend, "ae_kqueue.c": backend,
        "ae.c": '#ifdef __linux__\n#include "ae_epoll.c"\n#else\n#include "ae_kqueue.c"\n#endif\n'
                "int run(void) { return poll_once(); }\n",
    }))
    assert calls[("ae.c", "poll_once")] == ("unresolved", None)


def test_one_definition_elsewhere_is_bound_and_says_what_scoped_it(tmp_path) -> None:
    """A definition the includes reach is an ``import``; one they do not
    reach is found among every function of the repository: ``name``."""
    calls = _edges(_analyze(tmp_path, {
        "lib.c": "int far_fn(void) { return 1; }\n",
        "inl.h": "static inline int near_fn(void) { return 2; }\n",
        "m.c": '#include "inl.h"\nint far_fn(void);\nint run(void) { return far_fn() + near_fn(); }\n',
    }))
    assert calls[("m.c", "far_fn")] == ("lib.c", "name")
    assert calls[("m.c", "near_fn")] == ("inl.h", "import")


@pytest.mark.parametrize("first, second", _ORDERS)
def test_a_prototype_nothing_defines_follows_the_same_rule(tmp_path, first, second) -> None:
    files = {
        f"{first}.h": "int shim(void);\n",
        f"{second}.h": "int shim(void);\n",
        "m.c": f'#include "{first}.h"\nint run(void) {{ return shim(); }}\n',
        "n.c": "int go(void) { return shim(); }\n",
    }
    calls = _edges(_analyze(tmp_path, files))
    assert calls[("m.c", "shim")] == (f"{first}.h", "import")
    assert calls[("n.c", "shim")] == ("unresolved", None)


@pytest.mark.parametrize("first, second", _ORDERS)
def test_a_function_held_as_a_value_follows_the_same_rule(tmp_path, first, second) -> None:
    """A callback argument, ``&f`` and a dispatch-table entry name a function
    as a call does: each of two modules registers ITS OWN ``on_event``."""
    module = (
        "void reg(void (*cb)(void));\n"
        "static void on_event(void) {}\n"
        "void init(void) { reg(on_event); }\n"
        "void (*taken)(void) = &on_event;\n"
        "static void (*table[])(void) = { on_event };\n"
    )
    result = _analyze(tmp_path, {f"{first}.c": module, f"{second}.c": module})
    for edge_type in ("calls", "references", "dispatches_to"):
        found = _edges(result, edge_type)
        for name in (first, second):
            hits = {k: v for k, v in found.items() if k[0] == f"{name}.c" and k[1] == "on_event"}
            assert hits and all(v[0] == f"{name}.c" for v in hits.values()), (edge_type, name, found)


def test_a_call_of_a_name_that_is_only_a_type_binds_nothing(tmp_path) -> None:
    calls = _edges(_analyze(tmp_path, {
        "t.h": "typedef struct point point;\nstruct point { int x; };\n",
        "m.c": '#include "t.h"\nint run(void) { return point(1); }\n',
    }))
    assert calls[("m.c", "point")] == ("unresolved", None)


def test_the_first_of_a_files_alternatives_is_kept(tmp_path) -> None:
    """Two ``#if`` alternatives of one name in one file are one function to
    its callers; the first is the one bound, as before the rule."""
    result = _analyze(tmp_path, {
        "a.c": "#ifdef _WIN32\nint open_it(void) { return 1; }\n#else\nint open_it(void) { return 2; }\n#endif\n"
               "int run(void) { return open_it(); }\n",
        "m.c": "int open_it(void);\nint go(void) { return open_it(); }\n",
    })
    by_id = {s.id: s for s in result.symbols}
    lines = sorted(
        by_id[e.dst].span.start_line for e in result.edges
        if e.edge_type == "calls" and e.is_resolved
    )
    assert lines == [2, 2]
