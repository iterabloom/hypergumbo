# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cmake.py
"""A call to the repository's own ``function()`` / ``macro()`` is a ``calls`` edge.

CMake keeps one table of commands, filled as files are processed: a command
is visible at a call when its definition was read before it, in the same
file, in a file the caller's file ``include()``s, or in a file processed
before the caller's directory was entered (an ancestor ``CMakeLists.txt``
that ``add_subdirectory()``s it, and what that one includes). Command names
are case-insensitive. The analyzer binds a call to the one definition its
file sees through those forms (``same_file`` / ``import``); two definitions
it sees, or a definition no form makes visible, is an unresolved edge; a
name nothing in the repository defines (``message``, ``add_library``) is the
language's own command and makes no edge. ``include()`` and
``add_subdirectory()`` are ``includes`` edges from the file to the file
they read.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core import resolved_by
from hypergumbo_core.analyze.base import make_file_id, make_module_import_dst
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.cmake import analyze_cmake_files


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _calls(edges: list[Edge]) -> list[Edge]:
    return [e for e in edges if e.edge_type == "calls"]


def _by_id(result) -> dict[str, object]:  # type: ignore[no-untyped-def]
    return {s.id: s for s in result.symbols}


def _target(result, edge: Edge) -> tuple[str, str] | None:  # type: ignore[no-untyped-def]
    sym = _by_id(result).get(edge.dst)
    return None if sym is None else (sym.path, sym.name)  # type: ignore[attr-defined]


def _caller(result, edge: Edge) -> str:  # type: ignore[no-untyped-def]
    sym = _by_id(result).get(edge.src)
    return edge.src if sym is None else sym.name  # type: ignore[attr-defined]


def test_a_call_in_the_same_file_binds_from_the_function_and_from_the_file(tmp_path: Path) -> None:
    _write(tmp_path, {"CMakeLists.txt": (
        "function(add_thing name)\n  message(STATUS ${name})\nendfunction()\n"
        "macro(setup)\n  add_thing(inner)\nendmacro()\n"
        "add_thing(core)\nsetup()\n"
    )})
    result = analyze_cmake_files(tmp_path)
    calls = _calls(result.edges)
    got = {(_caller(result, e), _target(result, e), e.resolved_by) for e in calls}
    file_id = make_file_id("cmake", "CMakeLists.txt")
    assert got == {
        ("setup", ("CMakeLists.txt", "add_thing"), resolved_by.SAME_FILE),
        (file_id, ("CMakeLists.txt", "add_thing"), resolved_by.SAME_FILE),
        (file_id, ("CMakeLists.txt", "setup"), resolved_by.SAME_FILE),
    }
    # ``message`` is CMake's own command: no edge names it.
    assert not [e for e in calls if "message" in e.dst]
    assert all(e.is_resolved and e.evidence_type == "ast_call" for e in calls)


def test_command_names_are_case_insensitive(tmp_path: Path) -> None:
    _write(tmp_path, {"CMakeLists.txt": "function(Add_Thing)\nendfunction()\nADD_THING()\nadd_thing()\n"})
    result = analyze_cmake_files(tmp_path)
    calls = _calls(result.edges)
    assert len(calls) == 2
    assert {_target(result, e) for e in calls} == {("CMakeLists.txt", "Add_Thing")}


def test_include_makes_the_included_files_commands_visible(tmp_path: Path) -> None:
    _write(tmp_path, {
        "CMakeLists.txt": "include(cmake/helpers.cmake)\nflags(core)\n",
        "cmake/helpers.cmake": "function(flags tgt)\nendfunction()\n",
        # A second ``flags`` no form makes visible to the root.
        "other/flags.cmake": "function(flags tgt)\nendfunction()\n",
    })
    result = analyze_cmake_files(tmp_path)
    (call,) = _calls(result.edges)
    assert _target(result, call) == ("cmake/helpers.cmake", "flags")
    assert call.resolved_by == resolved_by.IMPORT
    includes = [e for e in result.edges if e.edge_type == "includes"]
    assert [(e.src, e.dst, e.evidence_type, e.is_resolved) for e in includes] == [(
        make_file_id("cmake", "CMakeLists.txt"), make_file_id("cmake", "cmake/helpers.cmake"),
        "include", True,
    )]


def test_a_subdirectory_sees_its_parents_commands_and_what_the_parent_includes(tmp_path: Path) -> None:
    _write(tmp_path, {
        "CMakeLists.txt": (
            "include(${CMAKE_CURRENT_SOURCE_DIR}/cmake/helpers.cmake)\n"
            "function(top_fn)\nendfunction()\nadd_subdirectory(sub)\n"
        ),
        "cmake/helpers.cmake": "function(flags tgt)\nendfunction()\n",
        "sub/CMakeLists.txt": "function(sub_fn)\n  top_fn()\nendfunction()\nflags(subl)\nsub_fn()\n",
    })
    result = analyze_cmake_files(tmp_path)
    got = {(_caller(result, e), _target(result, e), e.resolved_by) for e in _calls(result.edges)}
    sub_file = make_file_id("cmake", "sub/CMakeLists.txt")
    assert got == {
        ("sub_fn", ("CMakeLists.txt", "top_fn"), resolved_by.IMPORT),
        (sub_file, ("cmake/helpers.cmake", "flags"), resolved_by.IMPORT),
        (sub_file, ("sub/CMakeLists.txt", "sub_fn"), resolved_by.SAME_FILE),
    }
    includes = {(e.dst, e.evidence_type) for e in result.edges if e.edge_type == "includes"}
    assert includes == {
        (make_file_id("cmake", "cmake/helpers.cmake"), "include"),
        (make_file_id("cmake", "sub/CMakeLists.txt"), "subdir_include"),
    }


def test_a_module_include_reads_the_module_path_and_sees_its_includers_commands(tmp_path: Path) -> None:
    _write(tmp_path, {
        "CMakeLists.txt": (
            'list(APPEND CMAKE_MODULE_PATH "${CMAKE_CURRENT_SOURCE_DIR}/cmake/modules")\n'
            "include(cmake/base.cmake)\ninclude(ModA)\nmoda_fn()\ninclude(GNUInstallDirs)\n"
        ),
        "cmake/base.cmake": "function(base_fn)\nendfunction()\n",
        "cmake/modules/ModA.cmake": "include(ModB)\nfunction(moda_fn)\n  base_fn()\n  modb_fn()\nendfunction()\n",
        "cmake/modules/ModB.cmake": "function(modb_fn)\nendfunction()\n",
    })
    result = analyze_cmake_files(tmp_path)
    got = {(_caller(result, e), _target(result, e), e.resolved_by) for e in _calls(result.edges)}
    assert got == {
        (make_file_id("cmake", "CMakeLists.txt"), ("cmake/modules/ModA.cmake", "moda_fn"), resolved_by.IMPORT),
        ("moda_fn", ("cmake/base.cmake", "base_fn"), resolved_by.IMPORT),
        ("moda_fn", ("cmake/modules/ModB.cmake", "modb_fn"), resolved_by.IMPORT),
    }
    includes = {(e.src, e.dst, e.is_resolved) for e in result.edges if e.edge_type == "includes"}
    root = make_file_id("cmake", "CMakeLists.txt")
    assert includes == {
        (root, make_file_id("cmake", "cmake/base.cmake"), True),
        (root, make_file_id("cmake", "cmake/modules/ModA.cmake"), True),
        (make_file_id("cmake", "cmake/modules/ModA.cmake"), make_file_id("cmake", "cmake/modules/ModB.cmake"), True),
        # CMake's own module: not a file of the tree.
        (root, make_module_import_dst("cmake", "GNUInstallDirs"), False),
    }


def test_two_visible_definitions_and_an_invisible_one_are_unresolved(tmp_path: Path) -> None:
    _write(tmp_path, {
        "CMakeLists.txt": (
            "include(a.cmake)\ninclude(b.cmake)\ndup()\nhidden()\n"
            "if(WIN32)\n  function(plat)\n  endfunction()\nelse()\n  function(plat)\n  endfunction()\nendif()\n"
            "plat()\n"
        ),
        "a.cmake": "function(dup)\nendfunction()\n",
        "b.cmake": "function(dup)\nendfunction()\n",
        # Never included, never added: its command is not visible to the root.
        "other/CMakeLists.txt": "function(hidden)\nendfunction()\n",
    })
    result = analyze_cmake_files(tmp_path)
    calls = _calls(result.edges)
    assert sorted(e.dst for e in calls) == [
        "cmake:external:0-0:dup:unresolved",
        "cmake:external:0-0:hidden:unresolved",
        "cmake:external:0-0:plat:unresolved",
    ]
    assert not any(e.is_resolved or e.resolved_by for e in calls)


def test_an_include_naming_no_readable_file_ends_at_a_stand_in(tmp_path: Path) -> None:
    _write(tmp_path, {"CMakeLists.txt": (
        "include(${SOMEWHERE}/x.cmake OPTIONAL)\nadd_subdirectory(third_party/absent)\n"
        "include($<IF:1,a,b>)\n"
    )})
    result = analyze_cmake_files(tmp_path)
    includes = {(e.dst, e.evidence_type, e.is_resolved) for e in result.edges if e.edge_type == "includes"}
    assert includes == {
        (make_module_import_dst("cmake", "${SOMEWHERE}/x.cmake"), "include", False),
        (make_module_import_dst("cmake", "third_party/absent"), "subdir_include", False),
    }


def test_rooted_paths_and_a_set_module_path_are_read(tmp_path: Path) -> None:
    _write(tmp_path, {
        "CMakeLists.txt": (
            "set(CMAKE_MODULE_PATH ${PROJECT_SOURCE_DIR}/mods)\nset(OTHER x)\n"
            "add_subdirectory(src)\nadd_subdirectory(${GENERATED_DIR})\n"
        ),
        "mods/Tools.cmake": "function(tool)\nendfunction()\n",
        "cmake/common.cmake": "function(common)\nendfunction()\n",
        "src/CMakeLists.txt": "include(${CMAKE_SOURCE_DIR}/cmake/common.cmake)\ninclude(Tools)\ncommon()\ntool()\n",
    })
    result = analyze_cmake_files(tmp_path)
    got = {(_target(result, e), e.resolved_by) for e in _calls(result.edges)}
    assert got == {
        (("cmake/common.cmake", "common"), resolved_by.IMPORT),
        (("mods/Tools.cmake", "tool"), resolved_by.IMPORT),
    }
    unresolved = {e.dst for e in result.edges if e.edge_type == "includes" and not e.is_resolved}
    assert unresolved == {make_module_import_dst("cmake", "${GENERATED_DIR}")}


def test_a_module_two_module_directories_hold_is_not_chosen(tmp_path: Path) -> None:
    _write(tmp_path, {
        "CMakeLists.txt": (
            "list(APPEND CMAKE_MODULE_PATH ${CMAKE_CURRENT_LIST_DIR}/a ${CMAKE_CURRENT_LIST_DIR}/b)\n"
            "include(Tools)\ntool()\n"
        ),
        "a/Tools.cmake": "function(tool)\nendfunction()\n",
        "b/Tools.cmake": "function(tool)\nendfunction()\n",
    })
    result = analyze_cmake_files(tmp_path)
    includes = {(e.dst, e.is_resolved) for e in result.edges if e.edge_type == "includes"}
    assert includes == {(make_module_import_dst("cmake", "Tools"), False)}
    assert [e.dst for e in _calls(result.edges)] == ["cmake:external:0-0:tool:unresolved"]


def test_a_relative_include_is_read_from_the_processing_cmakelists_directory(tmp_path: Path) -> None:
    # include() states no rule for a relative path; the narrowest reading is
    # the current source directory: the CMakeLists.txt being processed, which
    # for an included module is its includer's. No directory above is tried.
    _write(tmp_path, {
        "CMakeLists.txt": "include(cmake/a.cmake)\nadd_subdirectory(sub)\n",
        "cmake/a.cmake": "include(b.cmake)\ninclude(${CMAKE_CURRENT_LIST_DIR}/c.cmake)\n",
        "b.cmake": "function(root_b)\nendfunction()\n",
        "cmake/b.cmake": "function(module_b)\nendfunction()\n",
        "cmake/c.cmake": "function(module_c)\nendfunction()\n",
        # Only the root holds cmake/x.cmake: sub's relative include misses.
        "sub/CMakeLists.txt": "include(cmake/x.cmake)\n",
        "cmake/x.cmake": "function(x)\nendfunction()\n",
    })
    result = analyze_cmake_files(tmp_path)
    includes = {(e.src, e.dst) for e in result.edges if e.edge_type == "includes"}
    a = make_file_id("cmake", "cmake/a.cmake")
    assert (a, make_file_id("cmake", "b.cmake")) in includes
    assert (a, make_file_id("cmake", "cmake/c.cmake")) in includes
    assert (make_file_id("cmake", "sub/CMakeLists.txt"), make_module_import_dst("cmake", "cmake/x.cmake")) in includes
    assert not {dst for _, dst in includes} & {make_file_id("cmake", "cmake/b.cmake"), make_file_id("cmake", "cmake/x.cmake")}


def test_a_module_two_directories_include_reads_a_relative_path_from_both(tmp_path: Path) -> None:
    _write(tmp_path, {
        "CMakeLists.txt": "add_subdirectory(x)\nadd_subdirectory(y)\n",
        "x/CMakeLists.txt": "include(../common/m.cmake)\n",
        "y/CMakeLists.txt": "include(../common/m.cmake)\n",
        # From x/ and from y/ ``local.cmake`` is two files: not chosen.
        "common/m.cmake": "include(local.cmake)\ninclude(${CMAKE_SOURCE_DIR}/shared.cmake)\n",
        "x/local.cmake": "",
        "y/local.cmake": "",
        "shared.cmake": "",
        # Included by no file: a relative include has no directory to read from.
        "orphan.cmake": "include(shared.cmake)\n",
    })
    result = analyze_cmake_files(tmp_path)
    got = {(e.src, e.dst, e.is_resolved) for e in result.edges if e.edge_type == "includes"
           if e.src in (make_file_id("cmake", "common/m.cmake"), make_file_id("cmake", "orphan.cmake"))}
    assert got == {
        (make_file_id("cmake", "common/m.cmake"), make_module_import_dst("cmake", "local.cmake"), False),
        (make_file_id("cmake", "common/m.cmake"), make_file_id("cmake", "shared.cmake"), True),
        (make_file_id("cmake", "orphan.cmake"), make_module_import_dst("cmake", "shared.cmake"), False),
    }
