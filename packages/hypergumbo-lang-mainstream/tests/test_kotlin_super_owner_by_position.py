# SPDX-License-Identifier: AGPL-3.0-or-later
"""``super.m()`` walks the bases of the class that contains it (WI-gikuk).

INV-dupol resolves ``super.m()`` through the enclosing class's
``base_classes``. The enclosing class was looked up by its bare NAME in a
run-wide table that keeps one class per name, so in ``a.Foo : BaseA`` and
``b.Foo : BaseB`` both ``super.m()`` calls walked whichever ``Foo``
registered last and reached the same base. The class is now the one whose
declaration node contains the call (by POSITION, core
``enclosing_declared_symbol``). Since ADR-0064 the call is reported with that
class (``enclosing_class``) and ``super_receiver``, and the inherited-calls
linker walks the class's ancestors past its own override: the base's ``m`` is
the one the file's imports, or the class's own package, make visible, not
whichever ``Base.m`` a name-keyed table kept.
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/kotlin.py
from __future__ import annotations

from pathlib import Path

from _kotlin_linked import analyze_and_link
from hypergumbo_lang_mainstream.kotlin import analyze_kotlin



def _bound_by_the_inherited_call_linker(edge) -> bool:
    """Site 1 of the linker: an ``own_type`` bind at its confidence, 0.90."""
    return (
        edge.is_resolved and edge.evidence_type == "ast_call"
        and edge.resolved_by == "own_type" and edge.confidence == 0.90
    )


_SUB = (
    "package {pkg}\n\nimport {base_pkg}.{base}\n\n"
    "class {cls} : {base}() {{\n    override fun m() {{\n        super.m()\n    }}\n}}\n"
)


def _super_targets(root: Path) -> dict[str, str]:
    """``{caller file: callee qualified name}`` for every resolved ``super.m()``."""
    result = analyze_and_link(root)
    by_id = {s.id: s for s in result.symbols}
    out = {}
    for e in result.edges:
        if e.edge_type == "calls" and _bound_by_the_inherited_call_linker(e):
            out[Path(by_id[e.src].path).name] = by_id[e.dst].qualified_name
    return out


def test_super_walks_the_bases_of_its_own_class(tmp_path: Path) -> None:
    (tmp_path / "bases.kt").write_text(
        "package p\n\nopen class BaseA {\n    open fun m() {}\n}\n\n"
        "open class BaseB {\n    open fun m() {}\n}\n")
    (tmp_path / "a.kt").write_text(_SUB.format(pkg="a", base_pkg="p", base="BaseA", cls="Foo"))
    (tmp_path / "b.kt").write_text(_SUB.format(pkg="b", base_pkg="p", base="BaseB", cls="Foo"))
    assert _super_targets(tmp_path) == {"a.kt": "p.BaseA.m", "b.kt": "p.BaseB.m"}


def test_super_reaches_the_imported_base_not_a_namesake(tmp_path: Path) -> None:
    """The walk follows the ``extends`` edge, whose base the analyzer resolves
    from the file's import by matching it against FILE PATHS
    (``_resolve_base_class_kotlin``): each ``Base`` is in the directory its
    package names, as in real trees. (Two ``Base`` files at the root would both
    reach the first ``Base`` by id; that is the inheritance edge's, not the
    call's, and ADR-0064's batch changes no inheritance edge.)"""
    for pkg in ("x", "y"):
        (tmp_path / pkg).mkdir()
        (tmp_path / pkg / "Base.kt").write_text(
            f"package {pkg}\n\nopen class Base {{\n    open fun m() {{}}\n}}\n")
    (tmp_path / "a.kt").write_text(_SUB.format(pkg="a", base_pkg="x", base="Base", cls="Foo"))
    (tmp_path / "b.kt").write_text(_SUB.format(pkg="b", base_pkg="y", base="Base", cls="Bar"))
    assert _super_targets(tmp_path) == {"a.kt": "x.Base.m", "b.kt": "y.Base.m"}


def test_two_nested_classes_of_one_name_in_one_file_keep_their_bases(
    tmp_path: Path,
) -> None:
    """Both nested classes are emitted as ``Inner``: one entry by name."""
    (tmp_path / "n.kt").write_text(
        "package n\n\nopen class BaseA {\n    open fun m() {}\n}\n\n"
        "open class BaseB {\n    open fun m() {}\n}\n\n"
        "class O1 {\n    class Inner : BaseA() {\n"
        "        override fun m() {\n            super.m()\n        }\n    }\n}\n\n"
        "class O2 {\n    class Inner : BaseB() {\n"
        "        override fun m() {\n            super.m()\n        }\n    }\n}\n")
    result = analyze_and_link(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    pairs = {
        (by_id[e.src].qualified_name, by_id[e.dst].qualified_name)
        for e in result.edges
        if e.edge_type == "calls" and _bound_by_the_inherited_call_linker(e)
    }
    assert pairs == {("n.O1.Inner.m", "n.BaseA.m"), ("n.O2.Inner.m", "n.BaseB.m")}


def test_this_and_callable_references_bind_the_own_class_member(tmp_path: Path) -> None:
    """``this.helper()``, ``::helper`` and ``this::helper`` in ``b.Foo`` are b's."""
    body = (
        "class Foo {{\n    fun helper() {{}}\n    fun m() {{\n"
        "        this.helper()\n        val f = ::helper\n        val g = this::helper\n"
        "    }}\n}}\n"
    )
    (tmp_path / "a.kt").write_text("package a\n\n" + body.format())
    (tmp_path / "b.kt").write_text("package b\n\n\n\n" + body.format())
    result = analyze_kotlin(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    edges = [
        e for e in result.edges
        if e.edge_type in ("calls", "references") and e.dst in by_id
        and by_id[e.dst].name == "Foo.helper"
    ]
    kinds = sorted((Path(by_id[e.src].path).name, e.evidence_type) for e in edges)
    assert kinds == sorted(
        (f, ev) for f in ("a.kt", "b.kt")
        for ev in ("ast_call", "callable_reference", "callable_reference")
    )
    assert [e.resolved_by for e in edges if e.edge_type == "calls"] == ["own_type"] * 2
    for e in edges:
        assert by_id[e.dst].path == by_id[e.src].path, (e.src, e.dst)


def test_a_base_of_the_child_package_needs_no_import(tmp_path: Path) -> None:
    """``a.Base`` and ``b.Base``: each package's ``Foo : Base()`` is its own."""
    for pkg in ("a", "b"):
        (tmp_path / pkg).mkdir()
        (tmp_path / pkg / "Base.kt").write_text(
            f"package {pkg}\n\nopen class Base {{\n    open fun m() {{}}\n}}\n")
        (tmp_path / pkg / "Foo.kt").write_text(
            f"package {pkg}\n\nclass Foo : Base() {{\n"
            "    override fun m() {\n        super.m()\n    }\n}\n")
    result = analyze_and_link(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    pairs = {
        (e.edge_type, by_id[e.src].qualified_name, by_id[e.dst].qualified_name)
        for e in result.edges
        if e.edge_type in ("extends", "calls") and e.src in by_id and e.dst in by_id
    }
    assert pairs == {
        ("extends", "a.Foo", "a.Base"), ("extends", "b.Foo", "b.Base"),
        ("calls", "a.Foo.m", "a.Base.m"), ("calls", "b.Foo.m", "b.Base.m"),
    }
