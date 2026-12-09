# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/make.py
"""``$(call name,...)`` is a ``calls`` edge; a prerequisite resolves within its own Makefile.

GNU make reads a Makefile and every file it ``include``s as one makefile
(GNU make manual, "Including Other Makefiles"), with one set of
variables and one set of targets. ``$(call name,...)`` expands the variable
``name`` ("The call Function"): a ``define`` or a recursively-expanded
``name = ...``. Variable names are case-sensitive ("Names of Variables");
the manual says nothing of target-name case, and targets are compared in
exact case too (the analyzer's choice). So a call, or a prerequisite, is looked up, exact case,
among what the caller's Makefile and the files it includes (or that include
it) declare: one is bound; several, or one only another Makefile declares,
are unresolved. All targets are collected before any prerequisite is read,
so ``all: foo`` before ``foo:`` resolves.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core import resolved_by
from hypergumbo_core.analyze.base import make_file_id
from hypergumbo_lang_mainstream.make import analyze_make_files


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _edges(result, edge_type: str) -> set[tuple[str, str, object]]:  # type: ignore[no-untyped-def]
    """(src name or id, "path:name" of dst or dst id, resolved_by) per edge of the type."""
    by_id = {s.id: s for s in result.symbols}
    out = set()
    for e in result.edges:
        if e.edge_type != edge_type:
            continue
        src, dst = by_id.get(e.src), by_id.get(e.dst)
        out.add((
            src.name if src is not None else e.src,
            f"{dst.path}:{dst.name}" if dst is not None else e.dst,
            e.resolved_by,
        ))
    return out


def test_a_call_in_a_recipe_binds_to_the_define(tmp_path: Path) -> None:
    _write(tmp_path, {"Makefile": (
        "define greet\n\t@echo hello $(1)\nendef\n"
        "V = $(1)-x\n"
        "all:\n\t$(call greet,world) $(call V,a)\n"
        "foo bar:\n\t@echo $(call  greet , x)\n"
    )})
    result = analyze_make_files(tmp_path)
    assert _edges(result, "calls") == {
        ("all", "Makefile:greet", resolved_by.SAME_FILE),
        # A recursively-expanded variable used as a function.
        ("all", "Makefile:V", resolved_by.SAME_FILE),
        # A rule with two targets runs its recipe for each.
        ("foo", "Makefile:greet", resolved_by.SAME_FILE),
        ("bar", "Makefile:greet", resolved_by.SAME_FILE),
    }
    calls = [e for e in result.edges if e.edge_type == "calls"]
    assert all(e.is_resolved and e.evidence_type == "ast_call" for e in calls)
    assert sorted(e.line for e in calls) == [6, 6, 8, 8]


def test_a_define_body_and_a_file_level_call_and_an_include(tmp_path: Path) -> None:
    _write(tmp_path, {
        "Makefile": (
            "include rules.mk\n"
            "define compile_one\n$(CC) -c $(1)\nendef\n"
            "X := $(call gen_rule,a)\n"
            "$(eval $(call gen_rule,b))\n"
        ),
        "rules.mk": "define gen_rule\n$(1).o: $(1).c\n\t$$(call compile_one,$(1).c)\nendef\n",
    })
    result = analyze_make_files(tmp_path)
    root = make_file_id("makefile", "Makefile")
    assert _edges(result, "calls") == {
        (root, "rules.mk:gen_rule", resolved_by.IMPORT),
        # The fragment sees what the Makefile that includes it declares.
        ("gen_rule", "Makefile:compile_one", resolved_by.IMPORT),
    }
    (inner,) = [e for e in result.edges if e.edge_type == "calls" and e.dst.endswith(":compile_one:function")]
    assert inner.line == 3
    assert sorted(e.line for e in result.edges if e.edge_type == "calls" and e.src == root) == [5, 6]


def test_what_no_visible_file_declares_is_unresolved_and_a_name_none_declares_is_no_edge(tmp_path: Path) -> None:
    _write(tmp_path, {
        "Makefile": (
            "include a.mk b.mk\n"
            "all:\n\t$(call dup) $(call hidden) $(call Greet) $(call nowhere) $(call $(F),x)\n"
            "define greet\nx\nendef\n"
        ),
        "a.mk": "define dup\na\nendef\n",
        "b.mk": "dup = b\n",
        "other/Makefile": "define hidden\nh\nendef\n",
    })
    result = analyze_make_files(tmp_path)
    assert _edges(result, "calls") == {
        ("all", "makefile:external:0-0:dup:unresolved", None),
        ("all", "makefile:external:0-0:hidden:unresolved", None),
    }


def test_call_of_a_built_in_function_name_is_the_built_in_not_the_variable(tmp_path: Path) -> None:
    # GNU make manual, "The call Function": "If variable is the name of a
    # built-in function, the built-in function is always invoked (even if a
    # make variable by that name also exists)."
    _write(tmp_path, {"Makefile": (
        "info = mine\ndefine shell\nx\nendef\ndefine mine\ny\nendef\n"
        "all:\n\t$(call info,hi) $(call shell,ls) $(call filter-out,a,a b) $(call mine)\n"
        "define wrap\n$$(call wildcard,*.c) $$(call mine)\nendef\n"
    )})
    result = analyze_make_files(tmp_path)
    assert _edges(result, "calls") == {
        ("all", "Makefile:mine", resolved_by.SAME_FILE),
        ("wrap", "Makefile:mine", resolved_by.SAME_FILE),
    }


def test_a_prerequisite_defined_later_in_the_makefile_resolves(tmp_path: Path) -> None:
    _write(tmp_path, {"Makefile": "all: foo lib.o\n\nfoo:\n\techo foo\n\nlib.o: lib.c\n\tcc -c lib.c\n"})
    result = analyze_make_files(tmp_path)
    assert _edges(result, "depends_on") == {
        ("all", "Makefile:foo", None),
        ("all", "Makefile:lib.o", None),
        ("lib.o", "makefile:lib.c:0-0:lib.c:target", None),
    }
    confidence = {e.dst.rsplit(":", 2)[-2]: e.confidence for e in result.edges if e.edge_type == "depends_on"}
    assert confidence == {"foo": 0.90, "lib.o": 0.90, "lib.c": 0.70}


def test_a_prerequisite_reads_its_own_makefile_and_its_includes_exact_case_targets_only(tmp_path: Path) -> None:
    _write(tmp_path, {
        "Makefile": "include common.mk\nCC = gcc\ndefine mkdir\nx\nendef\nall: Foo CC mkdir common foo\nfoo:\n\techo\n",
        "common.mk": "common:\n\techo common\n",
        # Another Makefile's target of the same name is not this one's.
        "sub/Makefile": "x: foo\n",
    })
    result = analyze_make_files(tmp_path)
    assert _edges(result, "depends_on") == {
        # Case-sensitive: ``Foo`` is not ``foo``.
        ("all", "makefile:Foo:0-0:Foo:target", None),
        # A variable or a define is no target.
        ("all", "makefile:CC:0-0:CC:target", None),
        ("all", "makefile:mkdir:0-0:mkdir:target", None),
        ("all", "common.mk:common", None),
        ("all", "Makefile:foo", None),
        ("x", "makefile:foo:0-0:foo:target", None),
    }


def test_a_target_two_rules_declare_is_not_chosen(tmp_path: Path) -> None:
    _write(tmp_path, {"Makefile": (
        "all: foo\nifeq ($(OS),Windows_NT)\nfoo:\n\techo win\nelse\nfoo:\n\techo other\nendif\n"
    )})
    result = analyze_make_files(tmp_path)
    assert _edges(result, "depends_on") == {("all", "makefile:foo:0-0:foo:target", None)}
