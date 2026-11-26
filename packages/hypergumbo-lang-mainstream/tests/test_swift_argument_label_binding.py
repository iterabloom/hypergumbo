# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Swift call never binds a project member its ARGUMENT LABELS do not admit
(INV-fatap).

`swift.py` resolved `recv.method(...)` on a typed receiver as
`f"{type_name}.{callee_name}"` in the symbol tables -- by BARE method name. Swift
identifies a method by its labels, so `removeItem(at:)` and `removeItem(atPath:)` are
different methods, and a project extension declaring one captured a call to the other:
the catalogued Foundation boundary vanished behind a resolved edge to a member the call
cannot compile against.

ADR-0064 (batch 5d) deleted that bind: a call on a typed receiver is now REPORTED with
its receiver's type (``receiver_type_hint``) and the number of arguments it writes
(``argument_count``), and the shared linkers find the method on the type. A member of
an extension of a type the repository does not declare (``extension FileManager``)
has no owner they know, so such a call stays open whatever its labels; and the
linkers choose among overloads by the number of arguments, not by labels (reported in
the batch's results as what the shared layer lacks). What is pinned here: the stub
and its facts, and that no label-incompatible member is bound.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.swift import analyze_swift


def _edges(root: Path, src: str) -> list[Edge]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.swift").write_text(src)
    return analyze_swift(root).edges


def _facts(edge: Edge) -> tuple[object, object]:
    """The reported call's receiver type and argument count."""
    meta = edge.meta or {}
    assert edge.is_resolved is False, edge.dst
    return meta.get("receiver_type_hint"), meta.get("argument_count")


def _call(edges: list[Edge], method: str) -> Edge:
    hits = [e for e in edges if e.edge_type == "calls" and method in e.dst]
    assert len(hits) == 1, [e.dst for e in edges if method in e.dst]
    return hits[0]


class TestLabelIncompatibleMembersDoNotCapture:
    def test_the_filed_repro(self, tmp_path: Path) -> None:
        """`removeItem(atPath:)` must not capture `removeItem(at:)`."""
        edges = _edges(tmp_path / "repro", (
            "import Foundation\n"
            "extension FileManager {\n"
            "    func removeItem(atPath p: String) -> Bool { return true }\n"
            "}\n"
            "func go(fm: FileManager) {\n"
            "    fm.removeItem(at: URL(fileURLWithPath: \"/x\"))\n"
            "}\n"
        ))
        edge = _call(edges, "removeItem")
        assert edge.is_resolved is False, edge.dst
        assert edge.dst == "swift:FileManager:0-0:removeItem:unresolved"

    def test_the_positive_control_is_reported_with_its_facts(self, tmp_path: Path) -> None:
        """A label-COMPATIBLE project member must still resolve, in the same shape."""
        edges = _edges(tmp_path / "ctl", (
            "import Foundation\n"
            "extension FileManager {\n"
            "    func createFile(atPath p: String) -> Bool { return true }\n"
            "}\n"
            "func go(fm: FileManager) {\n"
            "    fm.createFile(atPath: \"/x\")\n"
            "}\n"
        ))
        edge = _call(edges, "createFile")
        assert edge.dst == "swift:FileManager:0-0:createFile:unresolved"
        assert _facts(edge) == ("FileManager", 1)

    def test_an_unlabelled_call_is_reported_with_its_facts(
        self, tmp_path: Path,
    ) -> None:
        """`func drop(_ x: Int)` is called `drop(1)`: the label is absent on BOTH sides."""
        edges = _edges(tmp_path / "wild", (
            "import Foundation\n"
            "extension FileManager {\n"
            "    func drop(_ x: Int) -> Bool { return true }\n"
            "}\n"
            "func go(fm: FileManager) {\n"
            "    fm.drop(1)\n"
            "}\n"
        ))
        assert _facts(_call(edges, "drop")) == ("FileManager", 1)

    def test_a_shorter_call_is_reported_with_its_facts(self, tmp_path: Path) -> None:
        """A call may omit a defaulted argument; that is not evidence against the bind."""
        edges = _edges(tmp_path / "dflt", (
            "import Foundation\n"
            "extension FileManager {\n"
            "    func sweep(atPath p: String, deep d: Bool = false) -> Bool { return true }\n"
            "}\n"
            "func go(fm: FileManager) {\n"
            "    fm.sweep(atPath: \"/x\")\n"
            "}\n"
        ))
        assert _facts(_call(edges, "sweep")) == ("FileManager", 1)

    def test_a_trailing_closure_counts_as_an_argument(
        self, tmp_path: Path,
    ) -> None:
        edges = _edges(tmp_path / "trail", (
            "import Foundation\n"
            "extension FileManager {\n"
            "    func each(body: () -> Void) { }\n"
            "}\n"
            "func go(fm: FileManager) {\n"
            "    fm.each { }\n"
            "}\n"
        ))
        assert _facts(_call(edges, "each")) == ("FileManager", 1)

    def test_a_global_symbol_is_gated_by_the_same_rule(self, tmp_path: Path) -> None:
        """The cross-file table takes the identical guard as the same-file one."""
        root = tmp_path / "glob"
        root.mkdir(parents=True, exist_ok=True)
        (root / "ext.swift").write_text(
            "import Foundation\n"
            "extension FileManager {\n"
            "    func removeItem(atPath p: String) -> Bool { return true }\n"
            "}\n"
        )
        (root / "use.swift").write_text(
            "import Foundation\n"
            "func go(fm: FileManager) {\n"
            "    fm.removeItem(at: URL(fileURLWithPath: \"/x\"))\n"
            "}\n"
        )
        edges = analyze_swift(root).edges
        hits = [
            e for e in edges
            if e.edge_type == "calls" and e.dst.endswith(":removeItem:unresolved")
        ]
        assert len(hits) == 1, [e.dst for e in edges if "removeItem" in e.dst]
        assert hits[0].dst == "swift:FileManager:0-0:removeItem:unresolved"

    def test_a_call_of_one_of_two_overloads_is_reported(
        self, tmp_path: Path,
    ) -> None:
        """The case that decided the label rule's design (291 true binds on
        Alamofire, ``headers.index(of:)`` beside ``index(after:)``): the call is
        reported as it is written, and whichever overload takes one argument is
        the linkers' to choose."""
        edges = _edges(tmp_path / "ovl", (
            "import Foundation\n"
            "extension FileManager {\n"
            "    func index(after i: Int) -> Int { return i }\n"
            "    func index(of name: String) -> Int { return 0 }\n"
            "}\n"
            "func go(fm: FileManager) {\n"
            "    _ = fm.index(of: \"x\")\n"
            "}\n"
        ))
        assert _facts(_call(edges, "index")) == ("FileManager", 1)

    def test_overloads_that_ALL_disagree_still_refuse(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "ovlno", (
            "import Foundation\n"
            "extension FileManager {\n"
            "    func removeItem(atPath p: String) -> Bool { return true }\n"
            "    func removeItem(named n: String) -> Bool { return true }\n"
            "}\n"
            "func go(fm: FileManager) {\n"
            "    fm.removeItem(at: URL(fileURLWithPath: \"/x\"))\n"
            "}\n"
        ))
        edge = _call(edges, "removeItem")
        assert edge.is_resolved is False, edge.dst
        assert edge.dst == "swift:FileManager:0-0:removeItem:unresolved"
