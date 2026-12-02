# SPDX-License-Identifier: AGPL-3.0-or-later
"""Method references and annotations mean the declaration visible from the file (WI-sokuh).

A ``Foo.m()`` call is reported with ``qualifier`` and the shared pass binds it
only to the ``Foo`` the caller's file can see: its imports, its package, a
qualified path (ADR-0064). A method reference ``Foo::m`` and an annotation
``@Ann`` are bound by the analyzer itself, and were bound by the run-wide,
package-less name table: ``Foo::m`` reached whichever ``Foo.m`` registered
last, ``this::m`` whose type declares no ``m`` reached any class's ``m``, and
``@Service`` imported from Spring reached a project class named ``Service``.

Each case below holds a namesake in another package, so a bind by name shows
as wrong. Each asserts the edge exists where the file does see the
declaration (reach) and is absent where it does not (the control).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.java import analyze_java


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _targets(tmp_path: Path, files: dict[str, str], caller: str, edge_type: str) -> list[str]:
    """The resolved ``edge_type`` targets of the symbol named ``caller``, as
    ``<path>:<name>`` (the path says which package's declaration it is)."""
    result = analyze_java(_write(tmp_path, files))
    by_id = {s.id: s for s in result.symbols}
    src = next(s.id for s in result.symbols if s.name == caller)
    edges: list[Edge] = [
        e for e in result.edges
        if e.edge_type == edge_type and e.src == src and e.is_resolved
    ]
    return sorted(f"{by_id[e.dst].path.rsplit('/', 2)[-2]}:{by_id[e.dst].name}" for e in edges)


def _foo(package: str) -> str:
    return f"package {package};\npublic class Foo {{ public static int m(int x) {{ return x; }} }}\n"


_REF = (
    "package app;\nimport {imp};\nimport java.util.function.IntUnaryOperator;\n"
    "public class {cls} {{ public void run() {{ IntUnaryOperator f = Foo::m; }} }}\n"
)


def test_a_type_reference_means_the_imported_type(tmp_path: Path) -> None:
    files = {
        "a/Foo.java": _foo("a"),
        "b/Foo.java": _foo("b"),
        "app/UsesA.java": _REF.format(imp="a.Foo", cls="UsesA"),
        "app/UsesB.java": _REF.format(imp="b.Foo", cls="UsesB"),
    }
    assert _targets(tmp_path / "1", files, "UsesA.run", "references") == ["a:Foo.m"]
    assert _targets(tmp_path / "2", files, "UsesB.run", "references") == ["b:Foo.m"]


def test_a_type_reference_the_file_cannot_see_is_not_bound(tmp_path: Path) -> None:
    """``Foo`` is imported from a library: no project ``Foo.m`` is meant."""
    files = {
        "a/Foo.java": _foo("a"),
        "app/Lib.java": _REF.format(imp="org.lib.Foo", cls="Lib"),
    }
    assert _targets(tmp_path, files, "Lib.run", "references") == []


def test_a_type_reference_reaches_the_same_package_and_a_qualified_path(tmp_path: Path) -> None:
    files = {
        "a/Foo.java": _foo("a"),
        "b/Foo.java": _foo("b"),
        "b/Near.java": (
            "package b;\nimport java.util.function.IntUnaryOperator;\n"
            "public class Near { public void run() { IntUnaryOperator f = Foo::m; } "
            "public void far() { IntUnaryOperator g = a.Foo::m; } }\n"
        ),
    }
    assert _targets(tmp_path / "1", files, "Near.run", "references") == ["b:Foo.m"]
    assert _targets(tmp_path / "2", files, "Near.far", "references") == ["a:Foo.m"]


def test_a_variable_receiver_means_its_declared_type(tmp_path: Path) -> None:
    """``f::m`` with ``a.Foo f``: the variable, not a type named ``f``."""
    files = {
        "a/Foo.java": "package a;\npublic class Foo { public int m(int x) { return x; } }\n",
        "b/Foo.java": "package b;\npublic class Foo { public int m(int x) { return x; } }\n",
        "app/Var.java": (
            "package app;\nimport a.Foo;\nimport java.util.function.IntUnaryOperator;\n"
            "public class Var { public void run(Foo f) { IntUnaryOperator g = f::m; } }\n"
        ),
    }
    assert _targets(tmp_path, files, "Var.run", "references") == ["a:Foo.m"]


def test_this_reference_binds_the_own_member_only(tmp_path: Path) -> None:
    files = {
        "other/Util.java": "package other;\npublic class Util { public void helper() {} }\n",
        "app/Main.java": (
            "package app;\npublic class Main {\n"
            "    public void own() {}\n"
            "    public void self() { Runnable r = this::own; Runnable s = this::helper; }\n"
            "}\n"
        ),
    }
    # Reach: the type's own ``own``; control: ``helper`` is not Main's, and
    # Util's ``helper`` is not what ``this::helper`` names.
    assert _targets(tmp_path, files, "Main.self", "references") == ["app:Main.own"]


def test_an_annotation_means_the_imported_type(tmp_path: Path) -> None:
    files = {
        "p/Ann.java": "package p;\npublic @interface Ann {}\n",
        "q/Ann.java": "package q;\npublic @interface Ann {}\n",
        "app/UsesP.java": "package app;\nimport p.Ann;\n@Ann\npublic class UsesP {}\n",
        "app/UsesQ.java": "package app;\nimport q.Ann;\n@Ann\npublic class UsesQ {}\n",
    }
    assert _targets(tmp_path / "1", files, "UsesP", "decorated_by") == ["p:Ann"]
    assert _targets(tmp_path / "2", files, "UsesQ", "decorated_by") == ["q:Ann"]


def test_a_library_annotation_is_not_a_project_namesake(tmp_path: Path) -> None:
    """``@Service`` imported from Spring is not the project's ``p.Service``;
    it stays an unresolved ``decorated_by`` edge naming ``Service``."""
    files = {
        "p/Service.java": "package p;\npublic class Service {}\n",
        "app/Svc.java": (
            "package app;\nimport org.springframework.stereotype.Service;\n"
            "@Service\npublic class Svc {}\n"
        ),
        "p/Local.java": "package p;\n@Service\npublic class Local {}\n",
    }
    result = analyze_java(_write(tmp_path, files))
    svc = next(s.id for s in result.symbols if s.name == "Svc")
    local = next(s.id for s in result.symbols if s.name == "Local")
    service = next(s.id for s in result.symbols if s.name == "Service")
    svc_edges = [e for e in result.edges if e.edge_type == "decorated_by" and e.src == svc]
    assert [e.is_resolved for e in svc_edges] == [False]
    assert svc_edges[0].dst.split(":")[-2] == "Service"
    # Control: the same-package ``@Service`` is the project's class.
    local_edges = [e for e in result.edges if e.edge_type == "decorated_by" and e.src == local]
    assert [(e.dst, e.is_resolved) for e in local_edges] == [(service, True)]
