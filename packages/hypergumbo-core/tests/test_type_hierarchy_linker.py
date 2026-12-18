# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for type hierarchy linker.

The type hierarchy linker creates `dispatches_to` edges from interface/abstract class
methods to their concrete implementations, enabling polymorphic call resolution.

Example use case:
- Interface `UserService` with method `findUser()`
- Class `UserServiceImpl implements UserService` with `findUser()`
- Existing call edge: `controller.findUser()` -> `UserService.findUser`
- New edge: `UserService.findUser` --dispatches_to--> `UserServiceImpl.findUser`

This allows code navigation tools to show "this interface method is implemented by..."
"""

import json
from typing import Any

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.type_hierarchy import (
    _extends_admits_dispatch,
    link_type_hierarchy,
    build_inheritance_maps,
    close_parent_to_children_transitively,
    find_implementing_methods,
    PASS_ID,
)
from hypergumbo_core.linkers.registry import LinkerContext


class TestBuildInheritanceMaps:
    """Tests for building inheritance maps from extends/implements edges."""

    def test_extends_edge_creates_parent_to_child_map(self) -> None:
        """Extends edges are indexed as parent -> [children]."""
        parent = Symbol(
            id="java:/app/Person.java:1-10:Person:class",
            name="Person",
            kind="class",
            language="java",
            path="/app/Person.java",
            span=Span(start_line=1, end_line=10, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        child = Symbol(
            id="java:/app/Employee.java:1-20:Employee:class",
            name="Employee",
            kind="class",
            language="java",
            path="/app/Employee.java",
            span=Span(start_line=1, end_line=20, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        extends_edge = Edge.create(
            src=child.id,
            dst=parent.id,
            edge_type="extends",
            line=1,
            origin="java",
            evidence_type="ast_extends",

            origin_run_id="test",
        )

        parent_to_children, interface_to_impls = build_inheritance_maps(
            [parent, child], [extends_edge]
        )

        assert parent.id in parent_to_children
        assert child.id in parent_to_children[parent.id]

    def test_implements_edge_creates_interface_to_impl_map(self) -> None:
        """Implements edges are indexed as interface -> [implementations]."""
        interface = Symbol(
            id="java:/app/UserService.java:1-10:UserService:interface",
            name="UserService",
            kind="interface",
            language="java",
            path="/app/UserService.java",
            span=Span(start_line=1, end_line=10, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        impl = Symbol(
            id="java:/app/UserServiceImpl.java:1-50:UserServiceImpl:class",
            name="UserServiceImpl",
            kind="class",
            language="java",
            path="/app/UserServiceImpl.java",
            span=Span(start_line=1, end_line=50, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        implements_edge = Edge.create(
            src=impl.id,
            dst=interface.id,
            edge_type="implements",
            line=1,
            origin="java",
            evidence_type="ast_implements",

            origin_run_id="test",
        )

        parent_to_children, interface_to_impls = build_inheritance_maps(
            [interface, impl], [implements_edge]
        )

        assert interface.id in interface_to_impls
        assert impl.id in interface_to_impls[interface.id]


class TestFindImplementingMethods:
    """Tests for finding method implementations across class hierarchy."""

    def test_finds_override_in_child_class(self) -> None:
        """Method in child class with same name is found as override."""
        parent_class = Symbol(
            id="java:/app/Parent.java:1-20:Parent:class",
            name="Parent",
            kind="class",
            language="java",
            path="/app/Parent.java",
            span=Span(start_line=1, end_line=20, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        parent_method = Symbol(
            id="java:/app/Parent.java:5-10:Parent.process:method",
            name="Parent.process",
            kind="method",
            language="java",
            path="/app/Parent.java",
            span=Span(start_line=5, end_line=10, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )
        child_class = Symbol(
            id="java:/app/Child.java:1-30:Child:class",
            name="Child",
            kind="class",
            language="java",
            path="/app/Child.java",
            span=Span(start_line=1, end_line=30, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        child_method = Symbol(
            id="java:/app/Child.java:10-20:Child.process:method",
            name="Child.process",
            kind="method",
            language="java",
            path="/app/Child.java",
            span=Span(start_line=10, end_line=20, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )

        extends_edge = Edge.create(
            src=child_class.id,
            dst=parent_class.id,
            edge_type="extends",
            line=1,
            origin="java",
            evidence_type="ast_extends",

            origin_run_id="test",
        )

        parent_to_children, _ = build_inheritance_maps(
            [parent_class, child_class, parent_method, child_method],
            [extends_edge],
        )

        overrides = find_implementing_methods(
            parent_method,
            parent_class,
            parent_to_children,
            [parent_class, child_class, parent_method, child_method],
        )

        assert len(overrides) == 1
        assert overrides[0].id == child_method.id


class TestLinkTypeHierarchy:
    """Tests for the full type hierarchy linking process."""

    def test_creates_dispatches_to_edge_for_override(self) -> None:
        """Parent method gets dispatches_to edge to child override."""
        parent_class = Symbol(
            id="java:/app/Animal.java:1-20:Animal:class",
            name="Animal",
            kind="class",
            language="java",
            path="/app/Animal.java",
            span=Span(start_line=1, end_line=20, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        parent_method = Symbol(
            id="java:/app/Animal.java:5-10:Animal.speak:method",
            name="Animal.speak",
            kind="method",
            language="java",
            path="/app/Animal.java",
            span=Span(start_line=5, end_line=10, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )
        child_class = Symbol(
            id="java:/app/Dog.java:1-30:Dog:class",
            name="Dog",
            kind="class",
            language="java",
            path="/app/Dog.java",
            span=Span(start_line=1, end_line=30, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        child_method = Symbol(
            id="java:/app/Dog.java:10-20:Dog.speak:method",
            name="Dog.speak",
            kind="method",
            language="java",
            path="/app/Dog.java",
            span=Span(start_line=10, end_line=20, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )

        extends_edge = Edge.create(
            src=child_class.id,
            dst=parent_class.id,
            edge_type="extends",
            line=1,
            origin="java",
            evidence_type="ast_extends",

            origin_run_id="test",
        )

        symbols = [parent_class, parent_method, child_class, child_method]
        edges = [extends_edge]
        ctx = LinkerContext(
            repo_root="/app",
            symbols=symbols,
            edges=edges,
        )

        result = link_type_hierarchy(ctx)

        # Should create one dispatches_to edge: Animal.speak -> Dog.speak
        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.src == parent_method.id
        assert edge.dst == child_method.id
        assert edge.edge_type == "dispatches_to"

    def test_interface_method_to_implementation(self) -> None:
        """Interface method gets dispatches_to edge to implementing class method."""
        interface = Symbol(
            id="java:/app/Service.java:1-10:Service:interface",
            name="Service",
            kind="interface",
            language="java",
            path="/app/Service.java",
            span=Span(start_line=1, end_line=10, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        interface_method = Symbol(
            id="java:/app/Service.java:3-3:Service.execute:method",
            name="Service.execute",
            kind="method",
            language="java",
            path="/app/Service.java",
            span=Span(start_line=3, end_line=3, start_col=4, end_col=30),
            origin="java",
            origin_run_id="test",
        )
        impl_class = Symbol(
            id="java:/app/ServiceImpl.java:1-50:ServiceImpl:class",
            name="ServiceImpl",
            kind="class",
            language="java",
            path="/app/ServiceImpl.java",
            span=Span(start_line=1, end_line=50, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        impl_method = Symbol(
            id="java:/app/ServiceImpl.java:10-20:ServiceImpl.execute:method",
            name="ServiceImpl.execute",
            kind="method",
            language="java",
            path="/app/ServiceImpl.java",
            span=Span(start_line=10, end_line=20, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )

        implements_edge = Edge.create(
            src=impl_class.id,
            dst=interface.id,
            edge_type="implements",
            line=1,
            origin="java",
            evidence_type="ast_implements",

            origin_run_id="test",
        )

        symbols = [interface, interface_method, impl_class, impl_method]
        edges = [implements_edge]
        ctx = LinkerContext(
            repo_root="/app",
            symbols=symbols,
            edges=edges,
        )

        result = link_type_hierarchy(ctx)

        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.src == interface_method.id
        assert edge.dst == impl_method.id
        assert edge.edge_type == "dispatches_to"

    def test_no_edge_when_no_override(self) -> None:
        """No edge created when child doesn't override parent method."""
        parent_class = Symbol(
            id="java:/app/Parent.java:1-20:Parent:class",
            name="Parent",
            kind="class",
            language="java",
            path="/app/Parent.java",
            span=Span(start_line=1, end_line=20, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        parent_method = Symbol(
            id="java:/app/Parent.java:5-10:Parent.compute:method",
            name="Parent.compute",
            kind="method",
            language="java",
            path="/app/Parent.java",
            span=Span(start_line=5, end_line=10, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )
        child_class = Symbol(
            id="java:/app/Child.java:1-30:Child:class",
            name="Child",
            kind="class",
            language="java",
            path="/app/Child.java",
            span=Span(start_line=1, end_line=30, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        # Child has a DIFFERENT method, not an override
        child_method = Symbol(
            id="java:/app/Child.java:10-20:Child.validate:method",
            name="Child.validate",
            kind="method",
            language="java",
            path="/app/Child.java",
            span=Span(start_line=10, end_line=20, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )

        extends_edge = Edge.create(
            src=child_class.id,
            dst=parent_class.id,
            edge_type="extends",
            line=1,
            origin="java",
            evidence_type="ast_extends",

            origin_run_id="test",
        )

        symbols = [parent_class, parent_method, child_class, child_method]
        edges = [extends_edge]
        ctx = LinkerContext(
            repo_root="/app",
            symbols=symbols,
            edges=edges,
        )

        result = link_type_hierarchy(ctx)

        assert len(result.edges) == 0

    def test_multiple_implementations(self) -> None:
        """Parent method with multiple children creates multiple edges."""
        parent_class = Symbol(
            id="java:/app/Shape.java:1-20:Shape:class",
            name="Shape",
            kind="class",
            language="java",
            path="/app/Shape.java",
            span=Span(start_line=1, end_line=20, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        parent_method = Symbol(
            id="java:/app/Shape.java:5-10:Shape.draw:method",
            name="Shape.draw",
            kind="method",
            language="java",
            path="/app/Shape.java",
            span=Span(start_line=5, end_line=10, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )
        circle_class = Symbol(
            id="java:/app/Circle.java:1-30:Circle:class",
            name="Circle",
            kind="class",
            language="java",
            path="/app/Circle.java",
            span=Span(start_line=1, end_line=30, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        circle_method = Symbol(
            id="java:/app/Circle.java:10-20:Circle.draw:method",
            name="Circle.draw",
            kind="method",
            language="java",
            path="/app/Circle.java",
            span=Span(start_line=10, end_line=20, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )
        square_class = Symbol(
            id="java:/app/Square.java:1-30:Square:class",
            name="Square",
            kind="class",
            language="java",
            path="/app/Square.java",
            span=Span(start_line=1, end_line=30, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        square_method = Symbol(
            id="java:/app/Square.java:10-20:Square.draw:method",
            name="Square.draw",
            kind="method",
            language="java",
            path="/app/Square.java",
            span=Span(start_line=10, end_line=20, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )

        extends_edge1 = Edge.create(
            src=circle_class.id,
            dst=parent_class.id,
            edge_type="extends",
            line=1,
            origin="java",
            evidence_type="ast_extends",

            origin_run_id="test",
        )
        extends_edge2 = Edge.create(
            src=square_class.id,
            dst=parent_class.id,
            edge_type="extends",
            line=1,
            origin="java",
            evidence_type="ast_extends",

            origin_run_id="test",
        )

        symbols = [
            parent_class, parent_method,
            circle_class, circle_method,
            square_class, square_method,
        ]
        edges = [extends_edge1, extends_edge2]
        ctx = LinkerContext(
            repo_root="/app",
            symbols=symbols,
            edges=edges,
        )

        result = link_type_hierarchy(ctx)

        assert len(result.edges) == 2
        dst_ids = {e.dst for e in result.edges}
        assert circle_method.id in dst_ids
        assert square_method.id in dst_ids
        for edge in result.edges:
            assert edge.src == parent_method.id
            assert edge.edge_type == "dispatches_to"

    def test_concrete_types_with_same_name_do_not_cross_dispatch(
        self,
    ) -> None:
        """Structs in different files sharing a type name don't cross-dispatch.

        Go regression: multiple packages can define a struct named 'Notifier',
        each with a 'Notify()' method.  The structural interface matcher
        creates 'implements' edges from each concrete Notifier to a single
        interface (e.g., notify.Notifier).  The type hierarchy linker must
        create dispatches_to edges from the interface method to each concrete
        method — but must NOT create edges between concrete methods.

        Collapsing every class of one name to a single ID (first match wins)
        puts every concrete struct's method among the interface's methods,
        so each concrete method is treated as a 'parent method' of the
        interface; matching overrides by class *name* rather than ID then
        emits every concrete method as an override of every other. For N
        implementers that is O(N²) false concrete→concrete edges.
        """
        # Interface: notify.Notifier at notify/notify.go
        iface = Symbol(
            id="go:/app/notify/notify.go:60-70:Notifier:interface",
            name="Notifier",
            kind="interface",
            language="go",
            path="/app/notify/notify.go",
            span=Span(start_line=60, end_line=70, start_col=0, end_col=1),
            origin="go",
            origin_run_id="test",
        )
        iface_method = Symbol(
            id="go:/app/notify/notify.go:62-62:Notifier.Notify:method",
            name="Notifier.Notify",
            kind="method",
            language="go",
            path="/app/notify/notify.go",
            span=Span(start_line=62, end_line=62, start_col=4, end_col=50),
            origin="go",
            origin_run_id="test",
        )

        # 3 concrete Notifier structs in different packages, all named
        # "Notifier" within their package, each with a Notify method.
        concretes = []
        concrete_methods = []
        for pkg in ("discord", "slack", "webhook"):
            struct = Symbol(
                id=f"go:/app/notify/{pkg}/{pkg}.go:10-20:Notifier:struct",
                name="Notifier",
                kind="struct",
                language="go",
                path=f"/app/notify/{pkg}/{pkg}.go",
                span=Span(
                    start_line=10, end_line=20, start_col=0, end_col=1,
                ),
                origin="go",
                origin_run_id="test",
            )
            method = Symbol(
                id=f"go:/app/notify/{pkg}/{pkg}.go:30-40:Notifier.Notify:method",
                name="Notifier.Notify",
                kind="method",
                language="go",
                path=f"/app/notify/{pkg}/{pkg}.go",
                span=Span(
                    start_line=30, end_line=40, start_col=0, end_col=1,
                ),
                origin="go",
                origin_run_id="test",
            )
            concretes.append(struct)
            concrete_methods.append(method)

        # Each concrete struct implements the interface
        implements_edges = [
            Edge.create(
                src=c.id,
                dst=iface.id,
                edge_type="implements",
                line=10,
                origin="go",
                evidence_type="ast_implements",

                origin_run_id="test",
            )
            for c in concretes
        ]

        symbols = [iface, iface_method] + concretes + concrete_methods
        ctx = LinkerContext(
            repo_root="/app",
            symbols=symbols,
            edges=implements_edges,
        )

        result = link_type_hierarchy(ctx)

        # Expected: 3 dispatches_to edges (interface → each concrete)
        # Buggy: 3 correct + 6 concrete→concrete false positives (9 total)
        iface_to_concrete = [
            e for e in result.edges
            if e.src == iface_method.id and e.edge_type == "dispatches_to"
        ]
        concrete_to_concrete = [
            e for e in result.edges
            if e.src in {m.id for m in concrete_methods}
            and e.edge_type == "dispatches_to"
        ]

        assert len(iface_to_concrete) == 3, (
            f"Expected 3 interface→concrete edges, got "
            f"{len(iface_to_concrete)}"
        )
        assert len(concrete_to_concrete) == 0, (
            f"Concrete methods should not dispatch to each other, got "
            f"{len(concrete_to_concrete)} false edges: "
            f"{[(e.src, e.dst) for e in concrete_to_concrete]}"
        )


class TestResolveMethodClassId:
    """Tests for _resolve_method_class_id helper."""

    def test_returns_none_for_method_with_no_class_name(self) -> None:
        """Method whose name is not qualified returns None."""
        from hypergumbo_core.linkers.type_hierarchy import (
            _resolve_method_class_id,
        )

        method = Symbol(
            id="py:/app/mod.py:1-5:bare_function:method",
            name="bare_function",
            kind="method",
            language="python",
            path="/app/mod.py",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="py",
            origin_run_id="test",
        )
        assert _resolve_method_class_id(method, {}, {}) is None

    def test_returns_none_for_unknown_class_name(self) -> None:
        """Method whose class name has no matching class returns None.

        This happens when a method references an external class that
        has no Symbol in the graph (e.g., stdlib types, vendor code).
        """
        from hypergumbo_core.linkers.type_hierarchy import (
            _resolve_method_class_id,
        )

        method = Symbol(
            id="py:/app/mod.py:1-5:External.foo:method",
            name="External.foo",
            kind="method",
            language="python",
            path="/app/mod.py",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="py",
            origin_run_id="test",
        )
        # class_ids_by_name is empty — class "External" is not a known class
        assert _resolve_method_class_id(method, {}, {}) is None

    def test_falls_back_to_first_candidate_when_no_same_file_match(
        self,
    ) -> None:
        """When no candidate class is in the method's file, use first.

        Go allows defining methods in a different file than their
        struct (same package).  When no candidate is in the method's file
        and the method records no declared name to choose by, the first
        candidate is taken.
        """
        from hypergumbo_core.linkers.type_hierarchy import (
            _resolve_method_class_id,
        )

        struct_a = Symbol(
            id="go:/app/types.go:1-10:Store:struct",
            name="Store",
            kind="struct",
            language="go",
            path="/app/types.go",
            span=Span(start_line=1, end_line=10, start_col=0, end_col=0),
            origin="go",
            origin_run_id="test",
        )
        # Method defined in a different file than the struct
        method = Symbol(
            id="go:/app/methods.go:1-5:Store.Get:method",
            name="Store.Get",
            kind="method",
            language="go",
            path="/app/methods.go",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="go",
            origin_run_id="test",
        )
        class_symbols = {struct_a.id: struct_a}
        class_ids_by_name = {"Store": [struct_a.id]}

        result = _resolve_method_class_id(
            method, class_ids_by_name, class_symbols,
        )
        assert result == struct_a.id

    @staticmethod
    def _go(kind: str, name: str, path: str, qualified: str | None) -> Symbol:
        return Symbol(
            id=f"go:{path}:1-5:{name}:{kind}", name=name, kind=kind, language="go",
            path=path, span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="go", origin_run_id="test", qualified_name=qualified,
        )

    def test_a_method_in_another_file_belongs_to_the_type_its_declared_name_says(self) -> None:
        """Go: a type's methods live in any file of its package (caddy's
        ``reverseproxy.Handler`` has methods in sibling files), so "the first
        type named Handler in the run" can be another package's. The
        method's own declared name, less its last segment, names its type."""
        from hypergumbo_core.linkers.type_hierarchy import (
            _resolve_method_class_id,
        )

        other = self._go("struct", "Handler", "caddyfile/handler.go", "caddyfile.Handler")
        wanted = self._go("struct", "Handler", "reverseproxy/types.go", "reverseproxy.Handler")
        method = self._go(
            "method", "Handler.ServeHTTP", "reverseproxy/streaming.go",
            "reverseproxy.Handler.ServeHTTP",
        )
        class_symbols = {other.id: other, wanted.id: wanted}
        ids = {"Handler": [other.id, wanted.id]}
        assert _resolve_method_class_id(method, ids, class_symbols) == wanted.id

    def test_an_owner_spelled_with_its_namespace_is_the_class_of_that_declared_name(self) -> None:
        """C++: a member defined out of class is named as its definition spells
        it, ``zmq::socket_t::bind``, and classes are indexed by their own name,
        ``socket_t``, so looked up by its whole spelling such a method belongs
        to no class. The owner's last segment finds the candidates and the
        method's declared name says which one."""
        from hypergumbo_core.linkers.type_hierarchy import (
            _resolve_method_class_id,
        )

        def cpp(kind: str, name: str, path: str, qualified: str) -> Symbol:
            return Symbol(
                id=f"cpp:{path}:1-5:{name.replace(':', '.')}:{kind}", name=name, kind=kind,
                language="cpp", path=path, origin="cpp", origin_run_id="test",
                span=Span(start_line=1, end_line=5, start_col=0, end_col=0), qualified_name=qualified,
            )

        other = cpp("class", "socket_t", "other/socket.hpp", "other::socket_t")
        wanted = cpp("class", "socket_t", "src/socket.hpp", "zmq::socket_t")
        method = cpp("method", "zmq::socket_t::bind", "src/socket.cpp", "zmq::socket_t::bind")
        nested = cpp("class", "part_t", "src/socket.hpp", "zmq::socket_t::part_t")
        nested_method = cpp(
            "method", "zmq::socket_t::part_t::spin", "src/socket.cpp", "zmq::socket_t::part_t::spin",
        )
        class_symbols = {s.id: s for s in (other, wanted, nested)}
        ids = {"socket_t": [other.id, wanted.id], "part_t": [nested.id]}
        assert _resolve_method_class_id(method, ids, class_symbols) == wanted.id
        assert _resolve_method_class_id(nested_method, ids, class_symbols) == nested.id
        # No class has that last segment: the method belongs to none.
        stray = cpp("method", "zmq::gone_t::f", "src/socket.cpp", "zmq::gone_t::f")
        assert _resolve_method_class_id(stray, ids, class_symbols) is None
        # Two classes of that last segment, neither declared under the owner
        # the method spells: none. One such class (a misparsed declaration
        # that lost its namespace): that one.
        elsewhere = cpp("method", "third::socket_t::poll", "third/socket.cpp", "third::socket_t::poll")
        assert _resolve_method_class_id(elsewhere, ids, class_symbols) is None
        lone = cpp("method", "third::part_t::poll", "third/part.cpp", "third::part_t::poll")
        assert _resolve_method_class_id(lone, ids, class_symbols) == nested.id

    def test_two_packages_of_one_declared_name_are_told_apart_by_directory(self) -> None:
        """Two directories both say ``package util``: their types share a
        declared name, and the method's type is the one in its directory."""
        from hypergumbo_core.linkers.type_hierarchy import (
            _resolve_method_class_id,
        )

        decoy = self._go("struct", "Store", "adecoy/store.go", "util.Store")
        wanted = self._go("struct", "Store", "util/store.go", "util.Store")
        method = self._go("method", "Store.Get", "util/get.go", "util.Store.Get")
        class_symbols = {decoy.id: decoy, wanted.id: wanted}
        ids = {"Store": [decoy.id, wanted.id]}
        assert _resolve_method_class_id(method, ids, class_symbols) == wanted.id
        # No type of that declared name beside the method: the first of that name.
        far = self._go("method", "Store.Put", "elsewhere/put.go", "util.Store.Put")
        assert _resolve_method_class_id(far, ids, class_symbols) == decoy.id
        # A method that records no declared name gets the first of that name.
        bare = self._go("method", "Store.Del", "util/del.go", None)
        assert _resolve_method_class_id(bare, ids, class_symbols) == decoy.id

    @staticmethod
    def _scala(kind: str, name: str, start: int, end: int) -> Symbol:
        return Symbol(
            id=f"scala:/app/P.scala:{start}-{end}:{name}:{kind}",
            name=name,
            kind=kind,
            language="scala",
            path="/app/P.scala",
            span=Span(start_line=start, end_line=end, start_col=0, end_col=0),
            origin="scala",
            origin_run_id="test",
        )

    @pytest.mark.parametrize("object_first", [True, False])
    def test_a_same_file_namesake_owns_the_method_only_if_it_contains_it(
        self, object_first: bool,
    ) -> None:
        """A class and its companion object share a name AND a file (gatling's
        ``LogFileParser``). The owner is the one whose span CONTAINS the method
        (INV-mozas), so the declaration order cannot decide it (WI-vidof)."""
        from hypergumbo_core.linkers.type_hierarchy import (
            _resolve_method_class_id,
        )

        obj = self._scala("object", "Parser", 3, 5)
        cls = self._scala("class", "Parser", 7, 9)
        in_class = self._scala("method", "Parser.readInt", 8, 8)
        in_object = self._scala("method", "Parser.magic", 4, 4)
        order = [obj, cls] if object_first else [cls, obj]
        class_symbols = {s.id: s for s in order}
        class_ids_by_name = {"Parser": [s.id for s in order]}

        assert _resolve_method_class_id(in_class, class_ids_by_name, class_symbols) == cls.id
        assert _resolve_method_class_id(in_object, class_ids_by_name, class_symbols) == obj.id

    def test_a_same_file_method_outside_every_namesake_keeps_the_file_pick(self) -> None:
        """No candidate contains the method (an out-of-line definition, a
        method in an extension): the same-file pick stands."""
        from hypergumbo_core.linkers.type_hierarchy import (
            _resolve_method_class_id,
        )

        cls = self._scala("class", "Parser", 7, 9)
        outside = self._scala("method", "Parser.extra", 20, 22)
        assert _resolve_method_class_id(
            outside, {"Parser": [cls.id]}, {cls.id: cls},
        ) == cls.id


class TestHelperFunctions:
    """Tests for helper functions."""

    def test_get_method_short_name_ruby_style(self) -> None:
        """Ruby-style Class#method extracts method name."""
        from hypergumbo_core.linkers.type_hierarchy import _get_method_short_name
        assert _get_method_short_name("UsersController#index") == "index"

    def test_get_method_short_name_plain(self) -> None:
        """Plain method name without separators returns unchanged."""
        from hypergumbo_core.linkers.type_hierarchy import _get_method_short_name
        assert _get_method_short_name("myMethod") == "myMethod"

    def test_get_class_name_from_meta(self) -> None:
        """Class name extracted from meta.class field."""
        from hypergumbo_core.linkers.type_hierarchy import _get_class_name_from_method

        method = Symbol(
            id="test:method",
            name="doSomething",
            kind="method",
            language="java",
            path="/app/Test.java",
            span=Span(start_line=1, end_line=1, start_col=0, end_col=10),
            meta={"class": "MyController"},
            origin="test",
            origin_run_id="test",
        )
        assert _get_class_name_from_method(method) == "MyController"

    def test_get_class_name_from_ruby_qualified_name(self) -> None:
        """Class name extracted from Ruby-style qualified name."""
        from hypergumbo_core.linkers.type_hierarchy import _get_class_name_from_method

        method = Symbol(
            id="ruby:test:method",
            name="UsersController#show",
            kind="method",
            language="ruby",
            path="/app/users_controller.rb",
            span=Span(start_line=1, end_line=1, start_col=0, end_col=10),
            origin="test",
            origin_run_id="test",
        )
        assert _get_class_name_from_method(method) == "UsersController"

    def test_get_class_name_returns_none_for_unqualified(self) -> None:
        """Returns None when class name cannot be determined."""
        from hypergumbo_core.linkers.type_hierarchy import _get_class_name_from_method

        method = Symbol(
            id="test:method",
            name="plainFunction",
            kind="method",
            language="python",
            path="/app/test.py",
            span=Span(start_line=1, end_line=1, start_col=0, end_col=10),
            origin="test",
            origin_run_id="test",
        )
        assert _get_class_name_from_method(method) is None


class TestEdgeCases:
    """Tests for edge cases and early returns."""

    def test_no_inheritance_edges_returns_empty(self) -> None:
        """When no inheritance edges exist, linker returns empty result."""
        # Just some classes with no inheritance
        class1 = Symbol(
            id="java:/app/Foo.java:1-10:Foo:class",
            name="Foo",
            kind="class",
            language="java",
            path="/app/Foo.java",
            span=Span(start_line=1, end_line=10, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        call_edge = Edge.create(
            src="test:caller",
            dst="test:callee",
            edge_type="calls",
            line=1,
            origin="test",
            evidence_type="test",

            origin_run_id="test",
        )

        ctx = LinkerContext(
            repo_root="/app",
            symbols=[class1],
            edges=[call_edge],
        )

        result = link_type_hierarchy(ctx)
        assert len(result.edges) == 0

    def test_find_implementing_methods_no_children(self) -> None:
        """Returns empty list when class has no children."""
        parent_class = Symbol(
            id="java:/app/Parent.java:1-20:Parent:class",
            name="Parent",
            kind="class",
            language="java",
            path="/app/Parent.java",
            span=Span(start_line=1, end_line=20, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        parent_method = Symbol(
            id="java:/app/Parent.java:5-10:Parent.process:method",
            name="Parent.process",
            kind="method",
            language="java",
            path="/app/Parent.java",
            span=Span(start_line=5, end_line=10, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )

        # Empty parent_to_children - no children for this class
        parent_to_children: dict[str, list[str]] = {}

        overrides = find_implementing_methods(
            parent_method,
            parent_class,
            parent_to_children,
            [parent_class, parent_method],
        )

        assert overrides == []

    def test_linker_entry_point_called_via_registry(self) -> None:
        """Linker entry point is callable via registry."""
        import importlib

        from hypergumbo_core.linkers.registry import run_linker
        # Re-import the linker module to force re-registration
        # (needed when registry is cleared by other tests)
        import hypergumbo_core.linkers.type_hierarchy as th_module
        importlib.reload(th_module)

        ctx = LinkerContext(
            repo_root="/app",
            symbols=[],
            edges=[],
        )

        result = run_linker("type-hierarchy-linker", ctx)
        assert result is not None
        assert result.edges == []


class TestDuplicateHandling:
    """Tests for duplicate edge prevention."""

    def test_duplicate_edges_prevented(self) -> None:
        """Same parent-child pair doesn't create duplicate edges.

        This can happen with diamond inheritance or complex hierarchies.
        """
        # Create a hierarchy where same method appears via multiple paths
        interface = Symbol(
            id="java:/app/Runnable.java:1-10:Runnable:interface",
            name="Runnable",
            kind="interface",
            language="java",
            path="/app/Runnable.java",
            span=Span(start_line=1, end_line=10, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        interface_method = Symbol(
            id="java:/app/Runnable.java:3-3:Runnable.run:method",
            name="Runnable.run",
            kind="method",
            language="java",
            path="/app/Runnable.java",
            span=Span(start_line=3, end_line=3, start_col=4, end_col=30),
            origin="java",
            origin_run_id="test",
        )
        impl_class = Symbol(
            id="java:/app/Worker.java:1-50:Worker:class",
            name="Worker",
            kind="class",
            language="java",
            path="/app/Worker.java",
            span=Span(start_line=1, end_line=50, start_col=0, end_col=1),
            origin="java",
            origin_run_id="test",
        )
        impl_method = Symbol(
            id="java:/app/Worker.java:10-20:Worker.run:method",
            name="Worker.run",
            kind="method",
            language="java",
            path="/app/Worker.java",
            span=Span(start_line=10, end_line=20, start_col=4, end_col=5),
            origin="java",
            origin_run_id="test",
        )

        # Create TWO implements edges (simulating duplicate in data)
        implements_edge1 = Edge.create(
            src=impl_class.id,
            dst=interface.id,
            edge_type="implements",
            line=1,
            origin="java",
            evidence_type="ast_implements",

            origin_run_id="test",
        )
        implements_edge2 = Edge.create(
            src=impl_class.id,
            dst=interface.id,
            edge_type="implements",
            line=2,  # Different line to make unique edge
            origin="java",
            evidence_type="ast_implements",

            origin_run_id="test",
        )

        symbols = [interface, interface_method, impl_class, impl_method]
        edges = [implements_edge1, implements_edge2]
        ctx = LinkerContext(
            repo_root="/app",
            symbols=symbols,
            edges=edges,
        )

        result = link_type_hierarchy(ctx)

        # Should still only have ONE dispatches_to edge despite duplicate implements
        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.src == interface_method.id
        assert edge.dst == impl_method.id


class TestLinkerRegistration:
    """Tests for linker registration and activation."""

    def test_linker_registered(self) -> None:
        """Type hierarchy linker is registered with correct metadata."""
        import importlib

        from hypergumbo_core.linkers.registry import get_linker
        # Re-import the linker module to force re-registration
        # (needed when registry is cleared by other tests)
        import hypergumbo_core.linkers.type_hierarchy as th_module
        importlib.reload(th_module)

        linker = get_linker("type-hierarchy-linker")
        assert linker is not None
        assert linker.name == "type-hierarchy-linker"
        assert "dispatch" in linker.description.lower() or "hierarchy" in linker.description.lower()


class TestTestFileConfidencePenalty:
    """Tests for test-file dispatches_to confidence penalty (WI-supok)."""

    def test_production_override_full_confidence(self) -> None:
        """Override in production code gets full 0.85 confidence."""
        parent = Symbol(
            id="java:/app/Service.java:1-5:Service:class",
            name="Service", kind="class", language="java",
            path="/app/Service.java",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        parent_method = Symbol(
            id="java:/app/Service.java:2-4:Service.process:method",
            name="Service.process", kind="method", language="java",
            path="/app/Service.java",
            span=Span(start_line=2, end_line=4, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        child = Symbol(
            id="java:/app/ServiceImpl.java:1-5:ServiceImpl:class",
            name="ServiceImpl", kind="class", language="java",
            path="/app/ServiceImpl.java",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        child_method = Symbol(
            id="java:/app/ServiceImpl.java:2-4:ServiceImpl.process:method",
            name="ServiceImpl.process", kind="method", language="java",
            path="/app/ServiceImpl.java",
            span=Span(start_line=2, end_line=4, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        extends_edge = Edge.create(
            src=child.id, dst=parent.id, edge_type="extends", line=1,

            origin="test", origin_run_id="test",
        )
        ctx = LinkerContext(
            symbols=[parent, parent_method, child, child_method],
            edges=[extends_edge], repo_root=None,
        )
        result = link_type_hierarchy(ctx)
        dispatch_edges = [e for e in result.edges if e.edge_type == "dispatches_to"]
        assert len(dispatch_edges) == 1
        assert dispatch_edges[0].confidence == 0.85

    def test_many_overrides_scale_rank_score_by_inverse_sqrt(self) -> None:
        """With N overrides, the 1/sqrt(N) fan-out dampener lives on rank_score,
        NOT confidence (WI-kabom + ADR-0039 ruling 3 / WI-botif).

        When an interface has many implementors (e.g., 19 Notifier impls), each
        dispatches_to edge is still a real dispatch (detection confidence = the
        in-band 0.85 type_hierarchy base), but its ranking prominence is damped by
        1/sqrt(N) so the N*M dispatch edges don't dominate ranking / reverse slices.
        """
        import math

        parent = Symbol(
            id="java:/app/Notifier.java:1-5:Notifier:interface",
            name="Notifier", kind="interface", language="java",
            path="/app/Notifier.java",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        parent_method = Symbol(
            id="java:/app/Notifier.java:2-4:Notifier.notify:method",
            name="Notifier.notify", kind="method", language="java",
            path="/app/Notifier.java",
            span=Span(start_line=2, end_line=4, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        # Create 8 implementors — enough to clearly show 1/sqrt(N) scaling.
        impl_symbols: list[Symbol] = []
        impl_methods: list[Symbol] = []
        impl_edges: list[Edge] = []
        for i in range(8):
            cls = Symbol(
                id=f"java:/app/Impl{i}.java:1-5:Impl{i}:class",
                name=f"Impl{i}", kind="class", language="java",
                path=f"/app/Impl{i}.java",
                span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
                origin="java", origin_run_id="test",
            )
            method = Symbol(
                id=f"java:/app/Impl{i}.java:2-4:Impl{i}.notify:method",
                name=f"Impl{i}.notify", kind="method", language="java",
                path=f"/app/Impl{i}.java",
                span=Span(start_line=2, end_line=4, start_col=0, end_col=0),
                origin="java", origin_run_id="test",
            )
            edge = Edge.create(
                src=cls.id, dst=parent.id, edge_type="implements", line=1,

                origin="test", origin_run_id="test",
            )
            impl_symbols.append(cls)
            impl_methods.append(method)
            impl_edges.append(edge)

        ctx = LinkerContext(
            symbols=[parent, parent_method] + impl_symbols + impl_methods,
            edges=impl_edges, repo_root=None,
        )
        result = link_type_hierarchy(ctx)
        dispatch_edges = [e for e in result.edges if e.edge_type == "dispatches_to"]
        assert len(dispatch_edges) == 8

        # With 8 overrides the dampener is 0.85 / sqrt(8) ≈ 0.30 — it lives
        # on rank_score; confidence stays the flat in-band 0.85 base.
        expected_rank = 0.85 / math.sqrt(8)
        for edge in dispatch_edges:
            assert edge.confidence == 0.85, (
                f"Expected in-band detection confidence 0.85, got {edge.confidence}"
            )
            assert edge.confidence_source == "evidence_derived"
            assert abs(edge.rank_score - expected_rank) < 0.01, (
                f"Expected rank_score ~{expected_rank:.2f} for 8 overrides, "
                f"got {edge.rank_score}"
            )

    def test_single_override_keeps_full_confidence(self) -> None:
        """With only 1 override, confidence stays at 0.85 (no scaling)."""
        parent = Symbol(
            id="java:/app/Base.java:1-5:Base:class",
            name="Base", kind="class", language="java",
            path="/app/Base.java",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        parent_method = Symbol(
            id="java:/app/Base.java:2-4:Base.run:method",
            name="Base.run", kind="method", language="java",
            path="/app/Base.java",
            span=Span(start_line=2, end_line=4, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        child = Symbol(
            id="java:/app/Derived.java:1-5:Derived:class",
            name="Derived", kind="class", language="java",
            path="/app/Derived.java",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        child_method = Symbol(
            id="java:/app/Derived.java:2-4:Derived.run:method",
            name="Derived.run", kind="method", language="java",
            path="/app/Derived.java",
            span=Span(start_line=2, end_line=4, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        extends_edge = Edge.create(
            src=child.id, dst=parent.id, edge_type="extends", line=1,

            origin="test", origin_run_id="test",
        )
        ctx = LinkerContext(
            symbols=[parent, parent_method, child, child_method],
            edges=[extends_edge], repo_root=None,
        )
        result = link_type_hierarchy(ctx)
        dispatch_edges = [e for e in result.edges if e.edge_type == "dispatches_to"]
        assert len(dispatch_edges) == 1
        assert dispatch_edges[0].confidence == 0.85

    def test_test_file_override_penalized(self) -> None:
        """Override in a test file gets the reduced 0.30 RANKING penalty on
        rank_score (WI-supok + ADR-0039 ruling 3); detection confidence stays
        the in-band 0.85 base (the dispatch is still real)."""
        parent = Symbol(
            id="java:/app/Service.java:1-5:Service:class",
            name="Service", kind="class", language="java",
            path="/app/Service.java",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        parent_method = Symbol(
            id="java:/app/Service.java:2-4:Service.process:method",
            name="Service.process", kind="method", language="java",
            path="/app/Service.java",
            span=Span(start_line=2, end_line=4, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        test_child = Symbol(
            id="java:/test/ServiceTest.java:1-5:TestImpl:class",
            name="TestImpl", kind="class", language="java",
            path="/test/ServiceTest.java",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        test_method = Symbol(
            id="java:/test/ServiceTest.java:2-4:TestImpl.process:method",
            name="TestImpl.process", kind="method", language="java",
            path="/test/ServiceTest.java",
            span=Span(start_line=2, end_line=4, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        extends_edge = Edge.create(
            src=test_child.id, dst=parent.id, edge_type="extends", line=1,

            origin="test", origin_run_id="test",
        )
        ctx = LinkerContext(
            symbols=[parent, parent_method, test_child, test_method],
            edges=[extends_edge], repo_root=None,
        )
        result = link_type_hierarchy(ctx)
        dispatch_edges = [e for e in result.edges if e.edge_type == "dispatches_to"]
        assert len(dispatch_edges) == 1
        assert dispatch_edges[0].confidence == 0.85, (
            "Detection confidence stays in-band; the penalty is a ranking signal"
        )
        assert dispatch_edges[0].rank_score == 0.30, (
            "Test file override should get the 0.30 ranking penalty on rank_score"
        )


class TestPerLanguageConcreteExtendsDispatch:
    """Tests for WI-sukav A1: per-language extends-virtual-dispatch flag.

    Some languages model concrete inheritance/composition with an `extends`
    edge but do NOT use virtual dispatch through it.  For these languages,
    the type hierarchy linker must NOT create dispatches_to edges from a
    parent's method to a child's same-named method via an `extends` edge.

    Languages with virtual dispatch through `extends`:
    - Java, Kotlin, Python, Ruby, Scala, Swift

    Languages WITHOUT virtual dispatch through `extends` (the hop is filtered,
    ``NO_VIRTUAL_EXTENDS_LANGUAGES``):
    - Go (struct embedding is composition, not inheritance)
    - Rust (no inheritance; struct/trait are separate concepts)

    Languages where the hop is admitted and each method pair is decided on
    its own (WI-digaj):
    - C++ (only `virtual` methods dispatch polymorphically)
    - C# (only an ``override`` method dispatches through a class parent)

    `implements` edges are unaffected — interface satisfaction is virtual
    dispatch in every language that has the concept.
    """

    @staticmethod
    def _make_struct(
        lang: str, pkg: str, sname: str, mname: str
    ) -> tuple[Symbol, Symbol]:
        """Build a (struct, method) pair under /app/<pkg>/<pkg>.<ext>."""
        ext = {
            "go": "go", "cpp": "cpp", "rust": "rs",
            "csharp": "cs", "java": "java", "python": "py",
        }[lang]
        path = f"/app/{pkg}/{pkg}.{ext}"
        struct = Symbol(
            id=f"{lang}:{path}:1-50:{sname}:struct",
            name=sname, kind="struct", language=lang, path=path,
            span=Span(start_line=1, end_line=50, start_col=0, end_col=1),
            origin=f"{lang}-v1", origin_run_id="test",
        )
        method = Symbol(
            id=f"{lang}:{path}:10-15:{sname}.{mname}:method",
            name=f"{sname}.{mname}", kind="method", language=lang, path=path,
            span=Span(start_line=10, end_line=15, start_col=0, end_col=1),
            origin=f"{lang}-v1", origin_run_id="test",
        )
        return struct, method

    def _run_concrete_extends(
        self, lang: str
    ) -> list[Edge]:
        """Build a parent struct + 4 children that 'extend' it, each with
        its own override.  Returns the dispatches_to edges produced.

        Mirrors alertmanager's timeinterval.go: InclusiveRange and 4
        embedders (WeekdayRange/DayOfMonthRange/MonthRange/YearRange),
        each with their own MarshalText.
        """
        parent_s, parent_m = self._make_struct(
            lang, "timeinterval_parent", "InclusiveRange", "MarshalText",
        )
        children = [
            self._make_struct(lang, f"timeinterval_{c}", c, "MarshalText")
            for c in (
                "WeekdayRange", "DayOfMonthRange", "MonthRange", "YearRange",
            )
        ]
        symbols = [parent_s, parent_m]
        edges: list[Edge] = []
        for cs, cm in children:
            symbols.extend([cs, cm])
            edges.append(Edge.create(
                src=cs.id, dst=parent_s.id, edge_type="extends",
                line=1, origin=f"{lang}-v1", evidence_type="ast_extends",

                origin_run_id="test",
            ))
        ctx = LinkerContext(
            repo_root="/app", symbols=symbols, edges=edges,
        )
        result = link_type_hierarchy(ctx)
        return [e for e in result.edges if e.edge_type == "dispatches_to"]

    def test_go_concrete_extends_does_not_dispatch(self) -> None:
        """Go struct embedding (extends) must not produce dispatches_to.

        Four sibling structs embed InclusiveRange, each with its own
        MarshalText; treating those as polymorphic overrides would emit false
        InclusiveRange.* dispatches_to edges.  In Go, embedding is composition,
        not virtual dispatch — calling `ir.MarshalText()` on a *InclusiveRange
        always lands in InclusiveRange.MarshalText regardless of any embedder.
        (history: WI-sukav)
        """
        edges = self._run_concrete_extends("go")
        assert edges == [], (
            f"Go concrete extends must not produce dispatches_to edges; "
            f"got {len(edges)}: {[(e.src, e.dst) for e in edges]}"
        )

    def test_cpp_concrete_extends_does_not_dispatch(self) -> None:
        """C++ inheritance without `virtual` is statically resolved.

        Decided per method (WI-digaj): these fixture classes record no
        ``virtual_members`` and their methods no ``virtual`` modifier, so no
        pair dispatches.
        """
        edges = self._run_concrete_extends("cpp")
        assert edges == [], (
            f"C++ concrete extends must not produce dispatches_to edges; "
            f"got {len(edges)}"
        )

    def test_rust_concrete_extends_does_not_dispatch(self) -> None:
        """Rust has no inheritance; only trait dispatch is virtual."""
        edges = self._run_concrete_extends("rust")
        assert edges == [], (
            f"Rust concrete extends must not produce dispatches_to edges; "
            f"got {len(edges)}"
        )

    def test_csharp_concrete_extends_does_not_dispatch(self) -> None:
        """C# dispatch through a class parent needs ``override`` on the child
        method (WI-digaj); these fixture methods carry no modifiers."""
        edges = self._run_concrete_extends("csharp")
        assert edges == [], (
            f"C# concrete extends must not produce dispatches_to edges; "
            f"got {len(edges)}"
        )

    def test_java_concrete_extends_still_dispatches(self) -> None:
        """Java: concrete extends → dispatches_to.

        Lock the per-language split: only the no-virtual-dispatch
        languages are filtered.  Java methods are virtual by default.
        """
        edges = self._run_concrete_extends("java")
        assert len(edges) == 4, (
            f"Java concrete extends must still produce 4 dispatches_to "
            f"edges (one per child override); got {len(edges)}"
        )

    def test_go_implements_still_dispatches(self) -> None:
        """`implements` edges are unaffected by the per-language gate.

        Interface satisfaction is virtual dispatch in every language that
        has the concept.  Go's structural interface matcher emits
        `implements` edges that must continue to drive dispatches_to.
        """
        iface = Symbol(
            id="go:/app/notify/notify.go:60-70:Notifier:interface",
            name="Notifier", kind="interface", language="go",
            path="/app/notify/notify.go",
            span=Span(start_line=60, end_line=70, start_col=0, end_col=1),
            origin="go", origin_run_id="test",
        )
        iface_method = Symbol(
            id="go:/app/notify/notify.go:62-62:Notifier.Notify:method",
            name="Notifier.Notify", kind="method", language="go",
            path="/app/notify/notify.go",
            span=Span(start_line=62, end_line=62, start_col=4, end_col=50),
            origin="go", origin_run_id="test",
        )
        impl_struct, impl_method = self._make_struct(
            "go", "discord", "Notifier", "Notify",
        )
        implements_edge = Edge.create(
            src=impl_struct.id, dst=iface.id, edge_type="implements",
            line=10, origin="go", evidence_type="ast_implements",

            origin_run_id="test",
        )
        ctx = LinkerContext(
            repo_root="/app",
            symbols=[iface, iface_method, impl_struct, impl_method],
            edges=[implements_edge],
        )
        result = link_type_hierarchy(ctx)
        dispatches = [
            e for e in result.edges if e.edge_type == "dispatches_to"
        ]
        assert len(dispatches) == 1, (
            f"Go implements edges must still produce dispatches_to; "
            f"got {len(dispatches)}"
        )
        assert dispatches[0].src == iface_method.id
        assert dispatches[0].dst == impl_method.id

    def test_unknown_language_extends_still_dispatches(self) -> None:
        """Languages not in the no-virtual list dispatch through extends.

        Default-allow keeps the linker conservative for analyzers we
        haven't yet investigated.  Only explicit no-virtual-dispatch
        languages are filtered.
        """
        edges = self._run_concrete_extends("python")
        assert len(edges) == 4, (
            "Python (default-allow) must still produce dispatches_to "
            "via concrete extends"
        )

    @pytest.mark.parametrize(("lang", "dispatches"), [
        ("java", False), ("csharp", False), ("cpp", False),
        # A static member does dispatch here: JS ``this.f()`` inside a static
        # method and Python classmethods reach the subclass's override.
        ("javascript", True), ("python", True),
    ])
    def test_static_methods_dispatch_only_where_statics_are_late_bound(
        self, lang: str, dispatches: bool,
    ) -> None:
        """WI-digaj: in C#, Java and C++ a static member is statically bound,
        so a same-named static in a subclass hides rather than overrides. That
        is not true in every language, so the guard is per language."""
        ext = {"java": "java", "csharp": "cs", "cpp": "cpp",
               "javascript": "js", "python": "py"}[lang]
        sep = "::" if lang == "cpp" else "."

        def typ(name: str, mods: list[str]) -> tuple[Symbol, Symbol]:
            path = f"/app/{name}.{ext}"
            cls = Symbol(
                id=f"{lang}:{path}:1-50:{name}:class", name=name, kind="class",
                language=lang, path=path, origin=f"{lang}-v1", origin_run_id="test",
                span=Span(start_line=1, end_line=50, start_col=0, end_col=1),
                modifiers=mods,
            )
            meth = Symbol(
                id=f"{lang}:{path}:10-15:{name}{sep}make:method",
                name=f"{name}{sep}make", kind="method", language=lang, path=path,
                origin=f"{lang}-v1", origin_run_id="test",
                span=Span(start_line=10, end_line=15, start_col=0, end_col=1),
                modifiers=["public", "static"],
            )
            return cls, meth

        parent, parent_m = typ("Base", ["abstract"])
        child, child_m = typ("Kid", [])
        edge = Edge.create(
            src=child.id, dst=parent.id, edge_type="extends", line=1,
            origin="inheritance-linker", evidence_type="ast_extends",
            origin_run_id="test",
        )
        result = link_type_hierarchy(LinkerContext(
            repo_root="/app", symbols=[parent, parent_m, child, child_m],
            edges=[edge],
        ))
        got = [e for e in result.edges if e.edge_type == "dispatches_to"]
        assert bool(got) is dispatches, [(e.src, e.dst) for e in got]

    def test_extends_with_unknown_src_symbol_defaults_to_allow(self) -> None:
        """An extends edge whose src symbol is not in the symbol list
        falls back to default-allow behavior (no language to filter on)."""
        parent = Symbol(
            id="java:/app/P.java:1-5:P:class",
            name="P", kind="class", language="java", path="/app/P.java",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        parent_method = Symbol(
            id="java:/app/P.java:2-4:P.foo:method",
            name="P.foo", kind="method", language="java", path="/app/P.java",
            span=Span(start_line=2, end_line=4, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        child = Symbol(
            id="java:/app/C.java:1-5:C:class",
            name="C", kind="class", language="java", path="/app/C.java",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        child_method = Symbol(
            id="java:/app/C.java:2-4:C.foo:method",
            name="C.foo", kind="method", language="java", path="/app/C.java",
            span=Span(start_line=2, end_line=4, start_col=0, end_col=0),
            origin="java", origin_run_id="test",
        )
        # Edge src points to an ID that is NOT among symbols passed to
        # build_inheritance_maps — exercise the fallback branch.
        extends_edge = Edge.create(
            src="java:/app/UNKNOWN.java:1-5:Ghost:class",
            dst=parent.id, edge_type="extends", line=1,

            origin="test", origin_run_id="test",
        )
        # The actual child is wired via a second normal extends edge
        # so the test still produces *some* dispatch graph state.
        normal_extends = Edge.create(
            src=child.id, dst=parent.id, edge_type="extends", line=1,

            origin="test", origin_run_id="test",
        )
        ctx = LinkerContext(
            repo_root="/app",
            symbols=[parent, parent_method, child, child_method],
            edges=[extends_edge, normal_extends],
        )
        result = link_type_hierarchy(ctx)
        dispatches = [
            e for e in result.edges if e.edge_type == "dispatches_to"
        ]
        # The known child still drives a dispatches_to; the unknown-src
        # extends is admitted under default-allow but contributes nothing
        # because its child symbol is not in the graph.
        assert len(dispatches) == 1
        assert dispatches[0].dst == child_method.id


class TestAbstractParentAdmitsDispatch:
    """WI-nizug: the deny-list gate admits an `extends` hop whose PARENT is abstract.

    Asking only whether the CHILD is abstract is the right question for
    interface-extends-interface, where both endpoints are abstract, and the
    wrong one for an abstract-base hierarchy: ``class Square : public Shape``
    (C++) or ``class Square : Shape`` (C#) is ``extends: Square -> Shape``
    with ``Square`` concrete, so no ``dispatches_to`` would be emitted however
    correct the producer was.
    A concrete child of an abstract parent exists to fill in that parent's
    abstract members, which callers reach through the parent's static type.
    """

    @staticmethod
    def _type(
        lang: str, name: str, kind: str, mods: list[str],
    ) -> tuple[Symbol, Symbol]:
        path = f"/app/{name}.{lang}"
        sep = "::" if lang in ("cpp", "rust") else "."
        cls = Symbol(
            id=f"{lang}:{path}:1-50:{name}:{kind}",
            name=name, kind=kind, language=lang, path=path,
            span=Span(start_line=1, end_line=50, start_col=0, end_col=1),
            origin=f"{lang}-v1", origin_run_id="test", modifiers=mods,
        )
        method = Symbol(
            id=f"{lang}:{path}:10-15:{name}{sep}area:method",
            name=f"{name}{sep}area", kind="method", language=lang, path=path,
            span=Span(start_line=10, end_line=15, start_col=0, end_col=1),
            origin=f"{lang}-v1", origin_run_id="test",
        )
        return cls, method

    def _dispatches(
        self, lang: str, parent_kind: str, parent_mods: list[str],
    ) -> tuple[list[Edge], Symbol, Symbol]:
        child_kind = "class" if lang in ("cpp", "csharp") else "struct"
        parent, parent_m = self._type(lang, "Shape", parent_kind, parent_mods)
        child, child_m = self._type(lang, "Square", child_kind, [])
        if lang == "csharp":
            # C# requires ``override`` to implement an abstract member, and the
            # per-method rule reads it (WI-digaj).
            child_m.modifiers = ["public", "override"]
        if lang == "cpp" and "abstract" in parent_mods:
            # The cpp analyzer emits an abstract class's pure virtual with
            # these modifiers (``_emit_cpp_pure_virtual``); the per-method rule
            # reads ``virtual`` off it (WI-digaj).
            parent_m.modifiers = ["public", "virtual", "abstract"]
        edge = Edge.create(
            src=child.id, dst=parent.id, edge_type="extends", line=1,
            origin="inheritance-linker", evidence_type="ast_extends",
            origin_run_id="test",
        )
        ctx = LinkerContext(
            repo_root="/app", symbols=[parent, parent_m, child, child_m],
            edges=[edge],
        )
        result = link_type_hierarchy(ctx)
        return (
            [e for e in result.edges if e.edge_type == "dispatches_to"],
            parent_m, child_m,
        )

    @pytest.mark.parametrize(("lang", "parent_kind", "parent_mods"), [
        ("cpp", "class", ["abstract"]),
        ("csharp", "class", ["abstract"]),
        # Go and Rust have no abstract classes; their abstract parent is the
        # inherently-abstract kind. No analyzer labels such a hop `extends`
        # today (struct -> interface is `implements`), so these pin the gate,
        # not a measured producer shape.
        ("go", "interface", []),
        ("rust", "trait", []),
    ])
    def test_abstract_parent_admits_dispatch(
        self, lang: str, parent_kind: str, parent_mods: list[str],
    ) -> None:
        """Every deny-list language admits a hop into an abstract parent."""
        edges, parent_m, child_m = self._dispatches(lang, parent_kind, parent_mods)
        assert [(e.src, e.dst) for e in edges] == [(parent_m.id, child_m.id)]

    @pytest.mark.parametrize(("lang", "parent_kind"), [
        ("cpp", "class"), ("go", "struct"), ("rust", "struct"),
    ])
    def test_concrete_parent_still_denied(self, lang: str, parent_kind: str) -> None:
        """Control: the same fixture with a concrete parent emits nothing."""
        edges, _, _ = self._dispatches(lang, parent_kind, [])
        assert edges == []

    def test_cpp_ancestry_walk_survives_a_diamond(self) -> None:
        """WI-digaj: the implicit-virtual walk visits a shared ancestor once.
        ``D : B, C`` with ``B : A`` and ``C : A``, nothing virtual anywhere, so
        ``D::g -> E::g`` (E : D) is name hiding, not dispatch."""
        def cls(name: str) -> Symbol:
            return Symbol(
                id=f"cpp:/app/{name}.h:1-50:{name}:class", name=name, kind="class",
                language="cpp", path=f"/app/{name}.h", origin="cpp-v1",
                origin_run_id="test",
                span=Span(start_line=1, end_line=50, start_col=0, end_col=1),
            )

        def meth(owner: str) -> Symbol:
            return Symbol(
                id=f"cpp:/app/{owner}.h:10-15:{owner}::g:method", name=f"{owner}::g",
                kind="method", language="cpp", path=f"/app/{owner}.h",
                origin="cpp-v1", origin_run_id="test",
                span=Span(start_line=10, end_line=15, start_col=0, end_col=1),
            )

        classes = {n: cls(n) for n in "ABCDE"}
        edges = [
            Edge.create(
                src=classes[c].id, dst=classes[p].id, edge_type="extends", line=1,
                origin="inheritance-linker", evidence_type="ast_extends",
                origin_run_id="test",
            )
            for c, p in (("B", "A"), ("C", "A"), ("D", "B"), ("D", "C"), ("E", "D"))
        ]
        result = link_type_hierarchy(LinkerContext(
            repo_root="/app",
            symbols=[*classes.values(), meth("D"), meth("E")],
            edges=edges,
        ))
        assert [e for e in result.edges if e.edge_type == "dispatches_to"] == []

    def test_csharp_concrete_parent_dispatches_to_an_override(self) -> None:
        """C# is not on the hop deny-list (WI-digaj): a concrete base's member
        that the child overrides is a virtual dispatch, the common C# shape."""
        edges, parent_m, child_m = self._dispatches("csharp", "class", [])
        assert [(e.src, e.dst) for e in edges] == [(parent_m.id, child_m.id)]

    def test_predicate_reads_parent(self) -> None:
        """The predicate itself: child concrete, parent abstract -> admit.

        Go is the deny-list language here: C# and C++ are not on the list
        (decided per method instead, WI-digaj), so the predicate admits every
        hop for them."""
        assert _extends_admits_dispatch(
            "go", "struct", [], parent_kind="interface",
        )
        assert not _extends_admits_dispatch(
            "go", "struct", [], parent_kind="struct", parent_modifiers=[],
        )
        # No parent known (an unresolved external base) -> child test alone.
        assert not _extends_admits_dispatch("go", "struct", [])
        assert _extends_admits_dispatch("go", "interface", [])
        assert _extends_admits_dispatch("cpp", "class", [])
        assert _extends_admits_dispatch("csharp", "class", [])

    def test_unresolved_external_parent_still_denied(self) -> None:
        """A parent with no in-tree symbol cannot be shown abstract.

        The inheritance linker mints ``{lang}:external:0-0:Name:unresolved``
        targets for external bases; with no symbol to read, the gate keeps
        the deny-list verdict rather than guessing.
        """
        child, child_m = self._type("go", "Square", "struct", [])
        edge = Edge.create(
            src=child.id, dst="go:external:0-0:Shape:unresolved",
            edge_type="extends", line=1, origin="inheritance-linker",
            evidence_type="ast_extends", origin_run_id="test",
        )
        assert build_inheritance_maps([child, child_m], [edge]) == ({}, {})


class TestAbstractBaseDispatchEndToEnd:
    """WI-nizug production path: real analyzers, full pipeline, real gate.

    The unit tests above hand the linker a hand-built edge. These run the
    C++ and C# analyzers and the inheritance linker, so they also pin that
    the producers mark the base abstract and label the hop ``extends``.
    """

    @staticmethod
    def _dispatch_names(tmp_path: Any, filename: str, source: str) -> set[tuple[str, str]]:
        (tmp_path / filename).write_text(source)
        out = tmp_path / "bm.json"
        run_behavior_map(
            repo_root=tmp_path, out_path=out,
            include_sketch_precomputed=False, progress=False,
        )
        bm = json.loads(out.read_text())
        names = {n["id"]: n["name"] for n in bm["nodes"]}
        return {
            (names[e["src"]], names[e["dst"]])
            for e in bm["edges"]
            if e["type"] == "dispatches_to" and e["src"] in names and e["dst"] in names
        }

    def test_cpp_abstract_base(self, tmp_path: Any) -> None:
        pairs = self._dispatch_names(
            tmp_path, "s.cpp",
            "class Shape { public: virtual int area() = 0; };\n"
            "class Square : public Shape { public: int area() override { return 1; } };\n"
            "class Plain { public: int f() { return 0; } };\n"
            "class PlainKid : public Plain { public: int f() { return 1; } };\n",
        )
        assert ("Shape::area", "Square::area") in pairs
        # Control: concrete-extends-concrete stays under the deny-list.
        assert ("Plain::f", "PlainKid::f") not in pairs

    def test_cpp_dispatch_is_decided_per_method(self, tmp_path: Any) -> None:
        """WI-digaj, C++ half: the class symbol (from the header) records which
        members are virtual / override / static, because the out-of-line
        definitions in the ``.cc`` carry none of those keywords."""
        (tmp_path / "shape.h").write_text(
            "class Shape {\n public:\n  virtual int area() = 0;\n  virtual int peri();\n"
            "  int describe();\n  static Shape* Create();\n};\n"
            "class Square : public Shape {\n public:\n  int area() override;\n"
            "  int peri() override;\n  int describe();\n  static Shape* Create();\n};\n"
            "class Plain {\n public:\n  virtual int f() { return 0; }\n  int g() { return 0; }\n};\n"
            "class Mid : public Plain {\n public:\n  int g() { return 1; }\n};\n"
            "class Leaf : public Mid {\n public:\n  int f() override { return 2; }\n"
            "  int g() { return 2; }\n};\n"
            "class Deep : public Plain {\n public:\n  int f() { return 3; }\n};\n"
            "class Deeper : public Deep {\n public:\n  int f() { return 4; }\n};\n"
        )
        pairs = self._dispatch_names(
            tmp_path, "shape.cc",
            '#include "shape.h"\n'
            "int Shape::peri() { return 0; }\nint Shape::describe() { return 0; }\n"
            "Shape* Shape::Create() { return nullptr; }\n"
            "int Square::area() { return 1; }\nint Square::peri() { return 1; }\n"
            "int Square::describe() { return 1; }\nShape* Square::Create() { return nullptr; }\n",
        )
        assert ("Shape::area", "Square::area") in pairs, "pure virtual"
        assert ("Shape::peri", "Square::peri") in pairs, "out-of-line virtual"
        assert ("Plain::f", "Leaf::f") in pairs, "concrete base, through a non-overriding middle"
        assert ("Deep::f", "Deeper::f") in pairs, "implicitly virtual: Plain::f is virtual"
        assert ("Shape::describe", "Square::describe") not in pairs, "non-virtual name hiding"
        assert ("Shape::Create", "Square::Create") not in pairs, "static never dispatches"
        assert ("Plain::g", "Mid::g") not in pairs
        assert ("Mid::g", "Leaf::g") not in pairs

    def test_cpp_a_virtual_destructor_dispatches_to_the_derived_ones(self, tmp_path: Any) -> None:
        """``delete base`` runs ``~Derived`` through a virtual ``~Base``: the
        names differ, so the pair is made by what they are. Virtual by the
        base's own keyword or by an ancestor's; a plain base's destructor
        dispatches to nothing, also from a class that overrides another's."""
        pairs = self._dispatch_names(
            tmp_path, "d.cpp",
            "struct Base { virtual ~Base(); virtual void f() {} };\nBase::~Base() {}\n"
            "struct Mid : Base { ~Mid() {} };\nstruct Leaf : Mid { ~Leaf() {} void f() {} };\n"
            "struct Plain { ~Plain() {} };\nstruct Kid : Plain, Base { ~Kid() override {} };\n",
        )
        assert pairs == {
            ("Base::~Base", "Mid::~Mid"), ("Base::~Base", "Leaf::~Leaf"),
            ("Mid::~Mid", "Leaf::~Leaf"), ("Base::~Base", "Kid::~Kid"),
            ("Base::f", "Leaf::f"),
        }

    def test_csharp_abstract_base(self, tmp_path: Any) -> None:
        pairs = self._dispatch_names(
            tmp_path, "S.cs",
            "abstract class Shape { public abstract int Area(); }\n"
            "class Square : Shape { public override int Area() { return 1; } }\n"
            "class Base2 { public int F() { return 0; } }\n"
            "class Kid2 : Base2 { public new int F() { return 1; } }\n",
        )
        assert ("Shape.Area", "Square.Area") in pairs
        assert ("Base2.F", "Kid2.F") not in pairs

    def test_csharp_dispatch_is_decided_per_method(self, tmp_path: Any) -> None:
        """WI-digaj: C# records ``override`` / ``new`` / ``static`` per method,
        so a class-parent pair dispatches exactly when the child method
        overrides. A per-HOP gate would give name-hiding methods across an
        abstract base an edge, and a CONCRETE base's virtual/override pair
        (the common C# shape) none."""
        pairs = self._dispatch_names(
            tmp_path, "S.cs",
            "abstract class Shape { public abstract int Area();"
            " public int Describe() { return 0; } public static int Make() { return 1; } }\n"
            "class Square : Shape { public override int Area() { return 1; }"
            " public new int Describe() { return 2; } public static int Make() { return 3; } }\n"
            "class Fancy : Square { public override int Area() { return 2; } }\n"
            "class Base { public virtual int F() { return 0; } public int G() { return 0; } }\n"
            "class Kid : Base { public override int F() { return 1; } public int G() { return 1; } }\n"
            "interface IRun { void Run(); }\n"
            "class Runner : IRun { public void Run() {} }\n",
        )
        assert ("Shape.Area", "Square.Area") in pairs
        assert ("Shape.Area", "Fancy.Area") in pairs, "concrete middle hop now admitted"
        assert ("Base.F", "Kid.F") in pairs, "concrete base virtual/override"
        assert ("IRun.Run", "Runner.Run") in pairs, "interface members need no override"
        assert ("Shape.Describe", "Square.Describe") not in pairs, "`new` hides"
        assert ("Shape.Make", "Square.Make") not in pairs, "static never dispatches"
        assert ("Base.G", "Kid.G") not in pairs, "non-virtual name hiding"


class TestCloseParentToChildrenTransitively:
    """Unit tests for the WI-firuj transitive-closure helper."""

    def test_empty_map(self) -> None:
        assert close_parent_to_children_transitively({}) == {}

    def test_single_hop_unchanged(self) -> None:
        m = {"A": ["B"]}
        assert close_parent_to_children_transitively(m) == {"A": ["B"]}

    def test_two_hop_chain(self) -> None:
        # A -> B -> C
        m = {"A": ["B"], "B": ["C"]}
        result = close_parent_to_children_transitively(m)
        assert sorted(result["A"]) == ["B", "C"]
        assert result["B"] == ["C"]

    def test_three_hop_chain(self) -> None:
        # A -> B -> C -> D
        m = {"A": ["B"], "B": ["C"], "C": ["D"]}
        result = close_parent_to_children_transitively(m)
        assert sorted(result["A"]) == ["B", "C", "D"]

    def test_diamond_no_double_visit(self) -> None:
        # A -> B, A -> C, B -> D, C -> D
        m = {"A": ["B", "C"], "B": ["D"], "C": ["D"]}
        result = close_parent_to_children_transitively(m)
        # D appears once even though A reaches it through both B and C.
        assert result["A"].count("D") == 1
        assert sorted(result["A"]) == ["B", "C", "D"]

    def test_self_cycle_safe(self) -> None:
        # Pathological self-cycle: A is its own child. Walk must
        # terminate. The input asserts A is a direct descendant of
        # itself, so the closure preserves it once; downstream the
        # linker's own self-dispatch guard prevents the edge emission.
        m = {"A": ["A"]}
        result = close_parent_to_children_transitively(m)
        assert result == {"A": ["A"]}

    def test_mutual_cycle_safe(self) -> None:
        # A -> B, B -> A
        m = {"A": ["B"], "B": ["A"]}
        result = close_parent_to_children_transitively(m)
        assert result["A"] == ["B"]
        assert result["B"] == ["A"]


class TestSkipLevelDispatch:
    """WI-firuj: type_hierarchy emits dispatches_to to transitive overrides
    even when an intermediate class doesn't override the parent method.
    """

    def _make_class(self, name: str, path: str | None = None) -> Symbol:
        path = path or f"/app/{name}.java"
        return Symbol(
            id=f"java:{path}:1-50:{name}:class",
            name=name, kind="class", language="java",
            path=path, span=Span(1, 50, 0, 1),
            origin="java", origin_run_id="test",
        )

    def _make_method(self, qualified: str, *, span: tuple[int, int] = (5, 10)) -> Symbol:
        cls = qualified.rsplit(".", 1)[0]
        return Symbol(
            id=f"java:/app/{cls}.java:{span[0]}-{span[1]}:{qualified}:method",
            name=qualified, kind="method", language="java",
            path=f"/app/{cls}.java", span=Span(span[0], span[1], 4, 5),
            origin="java", origin_run_id="test",
        )

    def test_skip_level_grandparent_to_grandchild(self) -> None:
        """A.foo defined; B(A) does NOT override; C(B) overrides → A.foo → C.foo."""
        a = self._make_class("A")
        a_foo = self._make_method("A.foo")
        b = self._make_class("B")
        # B does NOT override foo.
        c = self._make_class("C")
        c_foo = self._make_method("C.foo")

        edges = [
            Edge.create(src=b.id, dst=a.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=c.id, dst=b.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
        ]
        ctx = LinkerContext(
            repo_root="/app", symbols=[a, a_foo, b, c, c_foo], edges=edges,
        )
        result = link_type_hierarchy(ctx)
        # A.foo dispatches to C.foo, the only override in the chain.
        dispatch_dsts = {e.dst for e in result.edges if e.src == a_foo.id}
        assert c_foo.id in dispatch_dsts

    def test_three_level_with_intermediate_override(self) -> None:
        """A.foo, B(A).foo overrides, C(B).foo overrides → A.foo dispatches to BOTH B.foo and C.foo."""
        a = self._make_class("A")
        a_foo = self._make_method("A.foo")
        b = self._make_class("B")
        b_foo = self._make_method("B.foo")
        c = self._make_class("C")
        c_foo = self._make_method("C.foo")

        edges = [
            Edge.create(src=b.id, dst=a.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=c.id, dst=b.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
        ]
        ctx = LinkerContext(
            repo_root="/app", symbols=[a, a_foo, b, b_foo, c, c_foo], edges=edges,
        )
        result = link_type_hierarchy(ctx)
        dispatches_from_a_foo = {e.dst for e in result.edges if e.src == a_foo.id}
        # A.foo dispatches to B.foo (direct child) AND C.foo (transitive).
        assert {b_foo.id, c_foo.id} <= dispatches_from_a_foo
        # B.foo dispatches to C.foo.
        dispatches_from_b_foo = {e.dst for e in result.edges if e.src == b_foo.id}
        assert c_foo.id in dispatches_from_b_foo

    def test_diamond_grandparent_no_double_emit(self) -> None:
        """A.foo with diamond inheritance: A → B, A → C, B → D, C → D, D.foo overrides.

        D should receive one dispatches_to edge from A.foo, not two.
        """
        a = self._make_class("A")
        a_foo = self._make_method("A.foo")
        b = self._make_class("B")
        c = self._make_class("C")
        d = self._make_class("D")
        d_foo = self._make_method("D.foo")
        edges = [
            Edge.create(src=b.id, dst=a.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=c.id, dst=a.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=d.id, dst=b.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=d.id, dst=c.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
        ]
        ctx = LinkerContext(
            repo_root="/app", symbols=[a, a_foo, b, c, d, d_foo], edges=edges,
        )
        result = link_type_hierarchy(ctx)
        dispatches_to_d_foo = [
            e for e in result.edges if e.src == a_foo.id and e.dst == d_foo.id
        ]
        # Exactly one A.foo → D.foo edge, despite two paths in the diamond.
        assert len(dispatches_to_d_foo) == 1

    def test_direct_override_regression_unaffected(self) -> None:
        """A.foo, B(A).foo overrides. Direct dispatch still works."""
        a = self._make_class("A")
        a_foo = self._make_method("A.foo")
        b = self._make_class("B")
        b_foo = self._make_method("B.foo")
        edges = [Edge.create(src=b.id, dst=a.id, edge_type="extends", line=1, origin="test", origin_run_id="test")]
        ctx = LinkerContext(
            repo_root="/app", symbols=[a, a_foo, b, b_foo], edges=edges,
        )
        result = link_type_hierarchy(ctx)
        assert any(e.src == a_foo.id and e.dst == b_foo.id for e in result.edges)

    def test_go_interface_embedding_skip_level(self) -> None:
        """Go interface embedding: IFoo, IBar embeds IFoo, BarImpl implements IBar.

        IR shape: BarImpl --implements--> IBar; IBar --extends--> IFoo.
        IBar does not override Foo (it only embeds it). BarImpl provides Foo.
        IFoo.Foo should dispatch to BarImpl.Foo through the transitive closure.
        """
        ifoo = Symbol(
            id="go:/app/foo.go:1-5:IFoo:interface",
            name="IFoo", kind="interface", language="go",
            path="/app/foo.go", span=Span(1, 5, 0, 1),
            origin="go", origin_run_id="test",
        )
        ifoo_method = Symbol(
            id="go:/app/foo.go:2-3:IFoo.Foo:method",
            name="IFoo.Foo", kind="method", language="go",
            path="/app/foo.go", span=Span(2, 3, 4, 5),
            origin="go", origin_run_id="test",
        )
        ibar = Symbol(
            id="go:/app/bar.go:1-5:IBar:interface",
            name="IBar", kind="interface", language="go",
            path="/app/bar.go", span=Span(1, 5, 0, 1),
            origin="go", origin_run_id="test",
        )
        # IBar does NOT define Foo — only embeds IFoo.
        bar_impl = Symbol(
            id="go:/app/impl.go:1-10:BarImpl:struct",
            name="BarImpl", kind="struct", language="go",
            path="/app/impl.go", span=Span(1, 10, 0, 1),
            origin="go", origin_run_id="test",
        )
        bar_impl_foo = Symbol(
            id="go:/app/impl.go:3-5:BarImpl.Foo:method",
            name="BarImpl.Foo", kind="method", language="go",
            path="/app/impl.go", span=Span(3, 5, 4, 5),
            origin="go", origin_run_id="test",
        )
        edges = [
            Edge.create(src=bar_impl.id, dst=ibar.id, edge_type="implements", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=ibar.id, dst=ifoo.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
        ]
        ctx = LinkerContext(
            repo_root="/app",
            symbols=[ifoo, ifoo_method, ibar, bar_impl, bar_impl_foo],
            edges=edges,
        )
        result = link_type_hierarchy(ctx)
        dispatch_dsts = {e.dst for e in result.edges if e.src == ifoo_method.id}
        assert bar_impl_foo.id in dispatch_dsts, (
            f"Expected IFoo.Foo to dispatch transitively to BarImpl.Foo via "
            f"IBar interface embedding; got dispatches={dispatch_dsts}"
        )

    def test_go_struct_embedding_chain_still_suppressed(self) -> None:
        """Carve-out narrowness regression: Go struct-extends-struct chain
        (3 hops, kind='struct' throughout) must NOT produce dispatches_to.

        The carve-out at _extends_admits_dispatch fires only when the child
        or the parent of a hop is an abstract type (WI-nizug). A struct chain
        in Go has neither and remains under the
        WI-sukav A1 deny-list: struct embedding is composition, not virtual
        dispatch. This test pairs with test_go_interface_embedding_skip_level
        — same chain topology, different kinds, opposite expected
        behavior — so any future broadening of the carve-out (e.g. adding
        'struct' to the override set) trips this regression.
        """
        a = Symbol(
            id="go:/app/a.go:1-5:A:struct",
            name="A", kind="struct", language="go",
            path="/app/a.go", span=Span(1, 5, 0, 1),
            origin="go", origin_run_id="test",
        )
        a_foo = Symbol(
            id="go:/app/a.go:2-3:A.Foo:method",
            name="A.Foo", kind="method", language="go",
            path="/app/a.go", span=Span(2, 3, 4, 5),
            origin="go", origin_run_id="test",
        )
        b = Symbol(
            id="go:/app/b.go:1-5:B:struct",
            name="B", kind="struct", language="go",
            path="/app/b.go", span=Span(1, 5, 0, 1),
            origin="go", origin_run_id="test",
        )
        # B does NOT define Foo — Go method-on-embedded-A would still resolve to A.Foo.
        c = Symbol(
            id="go:/app/c.go:1-10:C:struct",
            name="C", kind="struct", language="go",
            path="/app/c.go", span=Span(1, 10, 0, 1),
            origin="go", origin_run_id="test",
        )
        c_foo = Symbol(
            id="go:/app/c.go:3-5:C.Foo:method",
            name="C.Foo", kind="method", language="go",
            path="/app/c.go", span=Span(3, 5, 4, 5),
            origin="go", origin_run_id="test",
        )
        edges = [
            Edge.create(src=b.id, dst=a.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=c.id, dst=b.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
        ]
        ctx = LinkerContext(
            repo_root="/app", symbols=[a, a_foo, b, c, c_foo], edges=edges,
        )
        result = link_type_hierarchy(ctx)
        dispatch_dsts = {e.dst for e in result.edges if e.src == a_foo.id}
        assert c_foo.id not in dispatch_dsts, (
            f"Go struct-extends-struct chain must remain suppressed under "
            f"WI-sukav A1; carve-out fires only for an abstract endpoint. "
            f"Got A.Foo dispatches={dispatch_dsts}"
        )

    def test_deep_interface_chain_three_hops(self) -> None:
        """Transitive closure must bridge 3-hop interface chains end-to-end.

        Tests the link_type_hierarchy + close_parent_to_children_transitively
        pipeline at depth 3 (the closure helper itself is unit-tested at
        depth 3 by test_three_hop_chain; the other SkipLevel tests top out at
        depth 2).

        IR shape: Impl --implements--> I3; I3 --extends--> I2;
                  I2 --extends--> I1; I1 --extends--> I0.
        I0 defines foo; I1, I2, I3 do not override; Impl provides foo.
        I0.foo must dispatch to Impl.foo through 3 hops of interface
        inheritance plus the final implements edge.
        """
        i0 = Symbol(
            id="typescript:/app/I0.ts:1-5:I0:interface",
            name="I0", kind="interface", language="typescript",
            path="/app/I0.ts", span=Span(1, 5, 0, 1),
            origin="typescript", origin_run_id="test",
        )
        i0_foo = Symbol(
            id="typescript:/app/I0.ts:2-3:I0.foo:method",
            name="I0.foo", kind="method", language="typescript",
            path="/app/I0.ts", span=Span(2, 3, 4, 5),
            origin="typescript", origin_run_id="test",
        )
        i1 = Symbol(
            id="typescript:/app/I1.ts:1-5:I1:interface",
            name="I1", kind="interface", language="typescript",
            path="/app/I1.ts", span=Span(1, 5, 0, 1),
            origin="typescript", origin_run_id="test",
        )
        i2 = Symbol(
            id="typescript:/app/I2.ts:1-5:I2:interface",
            name="I2", kind="interface", language="typescript",
            path="/app/I2.ts", span=Span(1, 5, 0, 1),
            origin="typescript", origin_run_id="test",
        )
        i3 = Symbol(
            id="typescript:/app/I3.ts:1-5:I3:interface",
            name="I3", kind="interface", language="typescript",
            path="/app/I3.ts", span=Span(1, 5, 0, 1),
            origin="typescript", origin_run_id="test",
        )
        impl = Symbol(
            id="typescript:/app/Impl.ts:1-10:Impl:class",
            name="Impl", kind="class", language="typescript",
            path="/app/Impl.ts", span=Span(1, 10, 0, 1),
            origin="typescript", origin_run_id="test",
        )
        impl_foo = Symbol(
            id="typescript:/app/Impl.ts:3-5:Impl.foo:method",
            name="Impl.foo", kind="method", language="typescript",
            path="/app/Impl.ts", span=Span(3, 5, 4, 5),
            origin="typescript", origin_run_id="test",
        )
        edges = [
            Edge.create(src=impl.id, dst=i3.id, edge_type="implements", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=i3.id, dst=i2.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=i2.id, dst=i1.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=i1.id, dst=i0.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
        ]
        ctx = LinkerContext(
            repo_root="/app",
            symbols=[i0, i0_foo, i1, i2, i3, impl, impl_foo],
            edges=edges,
        )
        result = link_type_hierarchy(ctx)
        dispatch_dsts = {e.dst for e in result.edges if e.src == i0_foo.id}
        assert impl_foo.id in dispatch_dsts, (
            f"Expected I0.foo to dispatch to Impl.foo through 3 hops of "
            f"interface inheritance (I0 → I1 → I2 → I3 → implements → Impl); "
            f"got dispatches={dispatch_dsts}"
        )

    def test_typescript_interface_chain_skip_level(self) -> None:
        """TypeScript: IFoo, IBar extends IFoo, Impl implements IBar.

        IR shape: Impl --implements--> IBar; IBar --extends--> IFoo.
        IBar declares no body for foo (inherits the contract). Impl provides foo.
        IFoo.foo should dispatch to Impl.foo through the transitive closure —
        validating that the linker handles implements+extends chained across
        the TypeScript language tag, not just Java extends-only chains.
        """
        ifoo = Symbol(
            id="typescript:/app/IFoo.ts:1-5:IFoo:interface",
            name="IFoo", kind="interface", language="typescript",
            path="/app/IFoo.ts", span=Span(1, 5, 0, 1),
            origin="typescript", origin_run_id="test",
        )
        ifoo_foo = Symbol(
            id="typescript:/app/IFoo.ts:2-3:IFoo.foo:method",
            name="IFoo.foo", kind="method", language="typescript",
            path="/app/IFoo.ts", span=Span(2, 3, 4, 5),
            origin="typescript", origin_run_id="test",
        )
        ibar = Symbol(
            id="typescript:/app/IBar.ts:1-5:IBar:interface",
            name="IBar", kind="interface", language="typescript",
            path="/app/IBar.ts", span=Span(1, 5, 0, 1),
            origin="typescript", origin_run_id="test",
        )
        # IBar does not redefine foo — it inherits IFoo.foo via extends.
        impl = Symbol(
            id="typescript:/app/Impl.ts:1-10:Impl:class",
            name="Impl", kind="class", language="typescript",
            path="/app/Impl.ts", span=Span(1, 10, 0, 1),
            origin="typescript", origin_run_id="test",
        )
        impl_foo = Symbol(
            id="typescript:/app/Impl.ts:3-5:Impl.foo:method",
            name="Impl.foo", kind="method", language="typescript",
            path="/app/Impl.ts", span=Span(3, 5, 4, 5),
            origin="typescript", origin_run_id="test",
        )
        edges = [
            Edge.create(src=impl.id, dst=ibar.id, edge_type="implements", line=1, origin="test", origin_run_id="test"),
            Edge.create(src=ibar.id, dst=ifoo.id, edge_type="extends", line=1, origin="test", origin_run_id="test"),
        ]
        ctx = LinkerContext(
            repo_root="/app",
            symbols=[ifoo, ifoo_foo, ibar, impl, impl_foo],
            edges=edges,
        )
        result = link_type_hierarchy(ctx)
        dispatch_dsts = {e.dst for e in result.edges if e.src == ifoo_foo.id}
        assert impl_foo.id in dispatch_dsts, (
            f"Expected IFoo.foo to dispatch transitively to Impl.foo via "
            f"IBar interface inheritance; got dispatches={dispatch_dsts}"
        )


# ---------------------------------------------------------------------------
# build_method_index: the module-public class -> short-method-name index.
# inherited_calls (priority=18) runs BEFORE type_hierarchy (priority=60), so
# both linkers build the index independently; the shared helper keeps the two
# the same without either reaching for a private name. (history: WI-gifar)
# ---------------------------------------------------------------------------


class TestBuildMethodIndexPublic:
    """Public module-level build_method_index helper."""

    def _cls(self, sid: str, name: str, path: str) -> Symbol:
        return Symbol(
            id=sid, name=name, kind="class", language="java", path=path,
            span=Span(start_line=1, end_line=5, start_col=0, end_col=0),
            origin="test", origin_run_id="test-run", meta=None,
        )

    def _method(self, sid: str, name: str, path: str) -> Symbol:
        return Symbol(
            id=sid, name=name, kind="method", language="java", path=path,
            span=Span(start_line=2, end_line=4, start_col=0, end_col=0),
            origin="test", origin_run_id="test-run", meta=None,
        )

    def test_public_name_is_importable(self) -> None:
        from hypergumbo_core.linkers.type_hierarchy import build_method_index
        assert callable(build_method_index)

    def test_builds_short_name_index_for_method_symbol(self) -> None:
        from hypergumbo_core.linkers.type_hierarchy import build_method_index

        foo_class = self._cls("java:/Foo.java:1-5:Foo:class", "Foo", "/Foo.java")
        foo_bar = self._method(
            "java:/Foo.java:2-4:Foo.bar:method", "Foo.bar", "/Foo.java"
        )
        index = build_method_index(
            [foo_class, foo_bar],
            class_ids_by_name={"Foo": [foo_class.id]},
            class_symbols={foo_class.id: foo_class},
        )
        # short name "bar" maps to (class_id, method_symbol)
        assert "bar" in index.methods_by_short_name
        entries = index.methods_by_short_name["bar"]
        assert len(entries) == 1
        cid, msym = entries[0]
        assert cid == foo_class.id
        assert msym.id == foo_bar.id

    def test_skips_non_method_symbols(self) -> None:
        from hypergumbo_core.linkers.type_hierarchy import build_method_index

        cls = self._cls("java:/X.java:1-5:X:class", "X", "/X.java")
        index = build_method_index(
            [cls],
            class_ids_by_name={"X": [cls.id]},
            class_symbols={cls.id: cls},
        )
        assert index.methods_by_short_name == {}

    def test_empty_symbol_list(self) -> None:
        from hypergumbo_core.linkers.type_hierarchy import build_method_index

        index = build_method_index([], class_ids_by_name={}, class_symbols={})
        assert index.symbol_by_id == {}
        assert index.methods_by_short_name == {}

    def test_legacy_classmethod_still_works(self) -> None:
        """_TypeHierarchyIndex.build delegates to build_method_index."""
        from hypergumbo_core.linkers.type_hierarchy import (
            _TypeHierarchyIndex,
            build_method_index,
        )

        cls = self._cls("java:/Foo.java:1-5:Foo:class", "Foo", "/Foo.java")
        bar = self._method(
            "java:/Foo.java:2-4:Foo.bar:method", "Foo.bar", "/Foo.java"
        )
        legacy = _TypeHierarchyIndex.build(
            [cls, bar],
            class_ids_by_name={"Foo": [cls.id]},
            class_symbols={cls.id: cls},
        )
        canonical = build_method_index(
            [cls, bar],
            class_ids_by_name={"Foo": [cls.id]},
            class_symbols={cls.id: cls},
        )
        assert legacy.methods_by_short_name == canonical.methods_by_short_name
        assert legacy.symbol_by_id.keys() == canonical.symbol_by_id.keys()


class TestDerivedFromNamesInheritancePath:
    """INV-rukor: a dispatch edge names the inheritance edges that justified it.

    The linker joins a parent method to an override BECAUSE an
    ``extends``/``implements`` path relates their classes. The endpoints alone
    cannot recover which path that was, so ``derived_from`` must name the
    consumed inheritance EDGES, ordered from the override's class upward.
    """

    @staticmethod
    def _sym(sid: str, name: str, kind: str, path: str) -> Symbol:
        return Symbol(
            id=sid, name=name, kind=kind, language="typescript", path=path,
            span=Span(1, 5, 0, 1), origin="typescript", origin_run_id="test",
        )

    def test_one_hop_names_the_implements_edge(self) -> None:
        iface = self._sym("typescript:/a/I.ts:1-5:I:interface", "I", "interface", "/a/I.ts")
        i_foo = self._sym("typescript:/a/I.ts:2-3:I.foo:method", "I.foo", "method", "/a/I.ts")
        impl = self._sym("typescript:/a/C.ts:1-9:C:class", "C", "class", "/a/C.ts")
        c_foo = self._sym("typescript:/a/C.ts:2-4:C.foo:method", "C.foo", "method", "/a/C.ts")
        impl_edge = Edge.create(
            src=impl.id, dst=iface.id, edge_type="implements", line=1,
            origin="typescript", origin_run_id="test",
        )
        ctx = LinkerContext(
            repo_root="/a", symbols=[iface, i_foo, impl, c_foo], edges=[impl_edge],
        )
        (edge,) = link_type_hierarchy(ctx).edges
        assert edge.derived_from == [i_foo.id, c_foo.id, impl_edge.id]

    def test_three_hop_path_is_named_child_first(self) -> None:
        i0 = self._sym("typescript:/a/I0.ts:1-5:I0:interface", "I0", "interface", "/a/I0.ts")
        i0_foo = self._sym("typescript:/a/I0.ts:2-3:I0.foo:method", "I0.foo", "method", "/a/I0.ts")
        i1 = self._sym("typescript:/a/I1.ts:1-5:I1:interface", "I1", "interface", "/a/I1.ts")
        i2 = self._sym("typescript:/a/I2.ts:1-5:I2:interface", "I2", "interface", "/a/I2.ts")
        impl = self._sym("typescript:/a/C.ts:1-9:C:class", "C", "class", "/a/C.ts")
        c_foo = self._sym("typescript:/a/C.ts:2-4:C.foo:method", "C.foo", "method", "/a/C.ts")
        e_impl = Edge.create(src=impl.id, dst=i2.id, edge_type="implements", line=1, origin="t", origin_run_id="t")
        e_21 = Edge.create(src=i2.id, dst=i1.id, edge_type="extends", line=1, origin="t", origin_run_id="t")
        e_10 = Edge.create(src=i1.id, dst=i0.id, edge_type="extends", line=1, origin="t", origin_run_id="t")
        ctx = LinkerContext(
            repo_root="/a", symbols=[i0, i0_foo, i1, i2, impl, c_foo],
            edges=[e_10, e_21, e_impl],
        )
        by_src = {e.src: e for e in link_type_hierarchy(ctx).edges}
        assert by_src[i0_foo.id].derived_from == [
            i0_foo.id, c_foo.id, e_impl.id, e_21.id, e_10.id,
        ]

    def test_names_only_edges_the_dispatch_gate_admitted(self) -> None:
        """A Go concrete ``extends`` (struct embeds struct) is filtered from the
        maps, so it can never appear in a chain; the admitted ``implements``
        path is the one named, and the denied hop is not traversed.

        The denied ``extends`` joins two concrete structs: a hop into an
        abstract parent is admitted in every language, so an ``extends`` on
        the same pair as the ``implements`` (``Dog -> Speaker``) would not be
        denied. (history: WI-nizug)
        """
        iface = Symbol(
            id="go:/a/i.go:1-5:Speaker:interface", name="Speaker", kind="interface",
            language="go", path="/a/i.go", span=Span(1, 5, 0, 1),
            origin="go", origin_run_id="t",
        )
        speak = Symbol(
            id="go:/a/i.go:2-3:Speaker.Speak:method", name="Speaker.Speak", kind="method",
            language="go", path="/a/i.go", span=Span(2, 3, 0, 1),
            origin="go", origin_run_id="t",
        )
        animal = Symbol(
            id="go:/a/a.go:1-9:Animal:struct", name="Animal", kind="struct",
            language="go", path="/a/a.go", span=Span(1, 9, 0, 1),
            origin="go", origin_run_id="t",
        )
        animal_speak = Symbol(
            id="go:/a/a.go:2-4:Animal.Speak:method", name="Animal.Speak", kind="method",
            language="go", path="/a/a.go", span=Span(2, 4, 0, 1),
            origin="go", origin_run_id="t",
        )
        dog = Symbol(
            id="go:/a/d.go:1-9:Dog:struct", name="Dog", kind="struct",
            language="go", path="/a/d.go", span=Span(1, 9, 0, 1),
            origin="go", origin_run_id="t",
        )
        dog_speak = Symbol(
            id="go:/a/d.go:2-4:Dog.Speak:method", name="Dog.Speak", kind="method",
            language="go", path="/a/d.go", span=Span(2, 4, 0, 1),
            origin="go", origin_run_id="t",
        )
        concrete = Edge.create(src=dog.id, dst=animal.id, edge_type="extends", line=1, origin="go", origin_run_id="t")
        impl = Edge.create(src=animal.id, dst=iface.id, edge_type="implements", line=2, origin="go", origin_run_id="t")
        ctx = LinkerContext(
            repo_root="/a",
            symbols=[iface, speak, animal, animal_speak, dog, dog_speak],
            edges=[concrete, impl],
        )
        (edge,) = link_type_hierarchy(ctx).edges
        assert (edge.src, edge.dst) == (speak.id, animal_speak.id)
        assert edge.derived_from == [speak.id, animal_speak.id, impl.id]
        assert concrete.id not in edge.derived_from
