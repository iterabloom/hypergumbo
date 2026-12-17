# SPDX-License-Identifier: AGPL-3.0-or-later
"""A C++ function defined with C linkage is public API (``is_exported``).

``extern "C"`` gives a function an unmangled name so that code outside the
C++ program can call it: a C API (``rocksdb_open``), a plugin entry point, a
foreign-function binding. Nothing in the tree has to call it. The analyzer
reads the linkage where the DEFINITION is written: inside an
``extern "C" { .. }`` block (at any depth, the ``#ifdef __cplusplus`` guarded
form included) or prefixed by ``extern "C"``.

Not exported by this rule: a ``static`` function or one in an unnamed
namespace (internal linkage, whatever the block says), a function under a
nearer ``extern "C++"``, a member function (its linkage is C++ always), and
every function outside such a block, which stays unobserved (``None``).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.cpp import analyze_cpp

SOURCE = """\
extern "C" {
int api_open(int x) { return x; }
static int api_static(int x) { return x; }
namespace inner { int in_namespace(int x) { return x; } }
namespace { int in_unnamed(int x) { return x; } }
struct Box { int member(int x) { return x; } };
extern "C++" { int back_to_cpp(int x) { return x; } }
}
extern "C" int api_single(int x) { return x; }
extern "C++" { int not_c(int x) { return x; } }
namespace n { int plain_in_namespace(int x) { return x; } }
int plain_top(int x) { return x; }
#ifdef __cplusplus
extern "C" {
#endif
int in_guarded(int x) { return x; }
#ifdef __cplusplus
}
#endif
int after_guard(int x) { return x; }
"""


def _callables(tmp_path: Path) -> dict[str, Symbol]:
    (tmp_path / "api.cc").write_text(SOURCE)
    found = {s.name.split("::")[-1]: s for s in analyze_cpp(tmp_path).symbols
             if s.kind in ("function", "method")}
    assert len(found) == 12, sorted(found)
    return found


def test_a_definition_with_c_linkage_is_exported(tmp_path: Path) -> None:
    found = _callables(tmp_path)
    assert found["api_open"].is_exported is True
    assert found["api_single"].is_exported is True
    assert found["in_namespace"].is_exported is True
    assert found["in_guarded"].is_exported is True


def test_internal_linkage_and_cpp_linkage_inside_the_block_are_not(tmp_path: Path) -> None:
    found = _callables(tmp_path)
    for name in ("api_static", "in_unnamed", "member", "back_to_cpp"):
        assert found[name].is_exported is None, name


def test_a_function_outside_a_c_linkage_block_stays_unobserved(tmp_path: Path) -> None:
    found = _callables(tmp_path)
    for name in ("not_c", "plain_in_namespace", "plain_top", "after_guard"):
        assert found[name].is_exported is None, name


def test_the_flag_moves_no_stable_id(tmp_path: Path) -> None:
    found = _callables(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    (other / "api.cc").write_text(
        SOURCE.replace('extern "C" int api_single', "int api_single"))
    plain = {s.name: s for s in analyze_cpp(other).symbols}
    assert plain["api_single"].is_exported is None
    assert plain["api_single"].stable_id == found["api_single"].stable_id


def test_c_linkage_is_recorded_as_a_fact(tmp_path: Path) -> None:
    """``meta["c_linkage"]`` marks exactly the C-linkage definitions: the name a
    foreign ``extern "C"`` declaration links to. ``is_exported`` alone cannot
    say it, since an export macro sets it on a C++-linkage function too."""
    found = _callables(tmp_path)
    linked = {name for name, s in found.items() if (s.meta or {}).get("c_linkage") is True}
    assert linked == {"api_open", "api_single", "in_namespace", "in_guarded"}
