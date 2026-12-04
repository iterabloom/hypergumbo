# SPDX-License-Identifier: AGPL-3.0-or-later
"""A C or C++ function its library declares with an export macro is public API.

A shared library names its API with a macro: ``ZSTDLIB_API size_t
ZSTD_compress(..);`` in the public header, where the macro expands to
``__declspec(dllexport)`` or ``__attribute__((visibility("default")))``. The
definition, in a ``.c`` file, is written without it. Nothing in the tree has
to call such a function, and ``dead-code-maybe`` listed every uncalled one.

The rule, read line by line as the preprocessor would (``include_closure``):

* an EXPORT MACRO is an object-like macro one of whose ``#define`` bodies, in
  any conditional branch and any file of the repository, holds
  ``dllexport``, ``dllimport`` or ``visibility("default")``, or names another
  export macro;
* a function is DECLARED EXPORTED where an export macro, or one of those
  attributes written out, stands in front of its prototype or definition;
* a function DEFINITION is exported when it is not ``static`` and its own
  file, or a header its file reaches, declares its name exported.

Stated limits: a macro whose every definition is empty or lies outside the
analysed tree marks nothing; a prototype in a header the definition's file
does not include marks nothing; a class exported by a macro
(``class API Foo {..}``) is not read.
"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from hypergumbo_core.cli import build_parser, cmd_dead_code_maybe, run_behavior_map
from hypergumbo_lang_mainstream.c import analyze_c
from hypergumbo_lang_mainstream.cpp import analyze_cpp
from hypergumbo_lang_mainstream.include_closure import (
    IncludeClosure,
    export_macros,
    exported_function_names,
    object_like_macro_bodies,
)

API_H = """\
#ifndef LIB_API_H
#define LIB_API_H
#if defined(_WIN32)
#  if defined(LIB_BUILD)
#    define LIB_EXPORT __declspec(dllexport)
#  else
#    define LIB_EXPORT __declspec (dllimport)
#  endif
#elif defined(__GNUC__)
#  define LIB_EXPORT __attribute__ ((visibility ("default")))
#else
#  define LIB_EXPORT
#endif
#define LIB_API LIB_EXPORT
#define LIB_NOTE(msg) __attribute__((deprecated(msg)))
#define LIB_PLAIN
#define LIB_VERSION 3
LIB_API int lib_open(const char *path);
LIB_API LIB_NOTE("use lib_open") int
lib_open_old(const char *path);
LIB_NOTE("x") LIB_API void *lib_handle (void);
LIB_PLAIN int lib_not_exported(int x);
int lib_plain_prototype(int x);
LIB_API extern int lib_counter;
LIB_API int lib_static_in_c(int x);
#endif
"""

LIB_C = """\
#include "api.h"
static int helper(int x) { return x; }
int lib_open(const char *path) { return helper(path != 0); }
int lib_open_old(const char *path) { return 0; }
void *lib_handle(void) { return 0; }
int lib_not_exported(int x) { return x; }
int lib_plain_prototype(int x) { return x; }
static int lib_static_in_c(int x) { return x; }
__attribute__((visibility("default"))) int direct_attribute(int x) { return x; }
LIB_API int prefixed_definition(int x) { return x; }
int uncalled(int x) { return x; }
"""

OTHER_C = """\
int lib_open(const char *path) { return 1; }
"""


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    return repo


class TestTheLineReader:
    def test_object_like_macro_bodies_keep_every_branch(self) -> None:
        bodies = object_like_macro_bodies(API_H.encode())
        assert len(bodies["LIB_EXPORT"]) == 4
        assert bodies["LIB_API"] == [b"LIB_EXPORT"]
        assert bodies["LIB_VERSION"] == [b"3"]
        # A function-like macro is not an object-like one, under its own
        # name or under its name cut short.
        assert set(bodies) == {
            "LIB_API_H", "LIB_EXPORT", "LIB_API", "LIB_PLAIN", "LIB_VERSION"}
        # The include guard: defined, with an empty body.
        assert bodies["LIB_API_H"] == [b""]

    def test_a_continued_define_is_one_body(self) -> None:
        bodies = object_like_macro_bodies(
            b'#define WIDE __attribute__ \\\n   ((visibility("default")))\n#define NEXT 1\n')
        assert export_macros(bodies) == {"WIDE"}
        assert bodies["NEXT"] == [b"1"]

    def test_export_macros_are_found_through_other_macros(self) -> None:
        bodies = object_like_macro_bodies(API_H.encode())
        assert export_macros(bodies) == {"LIB_EXPORT", "LIB_API"}

    def test_a_macro_with_only_empty_bodies_is_no_export_macro(self) -> None:
        assert export_macros(object_like_macro_bodies(b"#define SQLITE_API\n")) == set()

    def test_exported_function_names(self) -> None:
        names = exported_function_names(
            API_H.encode(), {"LIB_EXPORT", "LIB_API"}, {"LIB_NOTE"})
        assert names == {"lib_open", "lib_open_old", "lib_handle", "lib_static_in_c"}

    def test_a_definition_and_a_written_out_attribute_declare_too(self) -> None:
        names = exported_function_names(LIB_C.encode(), {"LIB_API"}, set())
        assert names == {"direct_attribute", "prefixed_definition"}

    def test_what_follows_the_macro_must_be_a_function(self) -> None:
        source = (
            b"API extern int counter;\n"
            b"API int table[] = { f(1) };\n"
            b"class API Widget { void m(); };\n"
            b"API void (*hook(void))(int);\n"
            b"API\n"
            b"#define OTHER 1\n"
            b"int after_directive(void);\n"
            b"struct S { API int member(void); };\n"
        )
        assert exported_function_names(source, {"API"}, set()) == {"member"}

    def test_a_macro_whose_body_declares_a_function_is_no_export_macro(self) -> None:
        """``DECLARE_F`` marks ``f``, inside its own body; what follows a use
        of it is not what it exports."""
        bodies = object_like_macro_bodies(
            b"#define EXP __declspec(dllexport)\n"
            b"#define DECLARE_F EXP int f(void);\n"
            b"#define DIRECT_F __declspec(dllexport) int g(void);\n"
            b"#define WITH_NOTE NOTE(\"n\") EXP\n"
        )
        assert export_macros(bodies, {"NOTE"}) == {"EXP", "WITH_NOTE"}

    def test_a_marker_in_a_comment_or_a_literal_declares_nothing(self) -> None:
        source = (
            b"/* API int in_comment(void); */\n"
            b"// API int in_line_comment(void);\n"
            b'const char *text = "API int in_string(void);";\n'
            b"char c = 'A';\n"
            b"API int real(void);\n"
        )
        assert exported_function_names(source, {"API"}, set()) == {"real"}

    def test_a_marker_on_a_continued_directive_line_declares_nothing(self) -> None:
        source = (
            b"#define DECLARE_ALL \\\n"
            b"    API int in_macro(void); \\\n"
            b"    API int in_macro_too(void);\n"
            b"API int real(void);\n"
        )
        assert exported_function_names(source, {"API"}, set()) == {"real"}

    def test_qualified_types_templates_and_a_linkage_string_are_read_past(self) -> None:
        source = (
            b"API ns::Type ns::make(void);\n"
            b"API std::vector<std::pair<int, int>> items(void);\n"
            b'API extern "C" int with_linkage(void);\n'
        )
        assert exported_function_names(source, {"API"}, set()) == {
            "make", "items", "with_linkage"}

    def test_what_cannot_be_read_to_its_end_declares_nothing(self) -> None:
        # An attribute whose parentheses never close; a quote that never
        # closes; a declaration longer than the reading goes.
        assert exported_function_names(
            b"API __attribute__((unclosed int f(void);\n", {"API"}, set()) == set()
        assert exported_function_names(
            b'API "unterminated int f(void);\n', {"API"}, set()) == set()
        far = b"API " + b"const " * 200 + b"int far_away(void);\n"
        assert exported_function_names(far, {"API"}, set()) == set()

    def test_no_marker_no_scan(self) -> None:
        assert exported_function_names(b"int f(void);\n", set(), set()) == set()


class TestTheClosure:
    def test_a_definitions_file_must_reach_the_declaration(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {"inc/api.h": API_H, "src/lib.c": LIB_C, "src/other.c": OTHER_C})
        closure = IncludeClosure(repo)
        lib = repo / "src" / "lib.c"
        assert closure.exported_functions(lib, lib.read_bytes()) == {
            "lib_open", "lib_open_old", "lib_handle", "lib_static_in_c",
            "direct_attribute", "prefixed_definition",
        }
        other = repo / "src" / "other.c"
        assert closure.exported_functions(other, other.read_bytes()) == set()

    def test_a_repository_with_no_export_macro(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {"a.h": "int f(void);\n", "a.c": '#include "a.h"\nint f(void) { return 0; }\n'})
        closure = IncludeClosure(repo)
        assert closure.exported_functions(repo / "a.c", (repo / "a.c").read_bytes()) == set()


class TestTheAnalyzers:
    def test_c_definitions(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {"inc/api.h": API_H, "src/lib.c": LIB_C, "src/other.c": OTHER_C})
        found = {(s.path.rsplit("/", 1)[-1], s.name): s for s in analyze_c(repo).symbols
                 if s.kind == "function" and "declaration" not in s.modifiers}
        assert len(found) == 11, sorted(found)
        for name in ("lib_open", "lib_open_old", "lib_handle", "direct_attribute",
                     "prefixed_definition"):
            assert found[("lib.c", name)].is_exported is True, name
        # Not exported: no export macro in front of its prototype; an empty
        # macro; static, whatever the header says; never declared.
        for name in ("lib_not_exported", "lib_plain_prototype", "lib_static_in_c", "helper",
                     "uncalled"):
            assert found[("lib.c", name)].is_exported is None, name
        # The same name in a file that does not include the header.
        assert found[("other.c", "lib_open")].is_exported is None

    def test_cpp_definitions(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {
            "inc/api.h": API_H,
            "src/lib.cpp": LIB_C + "namespace n { int lib_handle(int x) { return x; } }\n"
                                   "struct T { int lib_open(int x) { return x; } };\n",
            # An exported name defined in an unnamed namespace is another,
            # internal, function.
            "src/own.cpp": '#include "api.h"\nnamespace { int lib_open_old(int x) { return x; } }\n',
        })
        symbols = analyze_cpp(repo).symbols
        in_unnamed = [s for s in symbols if s.path.endswith("own.cpp") and s.kind == "function"]
        assert len(in_unnamed) == 1
        assert in_unnamed[0].is_exported is None
        found = {s.name: s for s in symbols
                 if s.kind in ("function", "method") and s.path.endswith("lib.cpp")}
        for name in ("lib_open", "lib_open_old", "lib_handle", "direct_attribute",
                     "prefixed_definition"):
            assert found[name].is_exported is True, name
        for name in ("lib_not_exported", "lib_static_in_c", "helper", "uncalled"):
            assert found[name].is_exported is None, name
        # A member function is not what the prototype declares.
        assert found["T::lib_open"].is_exported is None

    def test_an_uncalled_api_function_is_no_dead_code_candidate(self, tmp_path: Path) -> None:
        repo = _repo(tmp_path, {"inc/api.h": API_H, "src/lib.c": LIB_C})
        map_file = tmp_path / "map.json"
        run_behavior_map(repo_root=repo, out_path=map_file, include_sketch_precomputed=False)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            assert cmd_dead_code_maybe(build_parser().parse_args([
                "dead-code-maybe", str(repo), "--input", str(map_file), "--format", "json",
            ])) == 0
        dead = {c["name"] for c in json.loads(out.getvalue())["dead_candidates"]}
        for exported in ("lib_open", "lib_open_old", "lib_handle", "direct_attribute",
                         "prefixed_definition"):
            assert exported not in dead, dead
        # ``helper`` is static and reached from the exported ``lib_open``.
        assert "helper" not in dead, dead
        # Controls: what no export reaches stays a candidate.
        assert {"uncalled", "lib_not_exported", "lib_static_in_c"} <= dead, dead
