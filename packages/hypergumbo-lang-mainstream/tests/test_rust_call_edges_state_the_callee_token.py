# SPDX-License-Identifier: AGPL-3.0-or-later
"""``meta["callee_token"]``: where a Rust call's callee NAME is written.

The Rust analyzer stamps each ``calls`` edge of a call expression with ``[line,
column]`` of the token that names the callee (line 1-indexed, column in UTF-8
bytes): the method name of ``a.b()``, the last segment of ``a::b()``, the
identifier of ``f()``. ``Edge.line`` is where the call EXPRESSION starts, so
every call of a chain written over several lines has the chain's first line,
the line of the statement the taint walk and the access-mode reading join it
to. The token is the position a semantic backend's index records for the same
call, and so the key on which two producers' accounts of it agree.

Each test finds the token in the source it wrote and compares positions.
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/rust.py
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Edge

from hypergumbo_lang_mainstream.rust import analyze_rust

BUILDER = """\
struct Foo;
impl Foo {
    fn new() -> Self { Foo }
    fn with_x(self, x: i32) -> Self { self }
    fn again(self) -> Self { Self::new() }
}
"""


def _edges(tmp_path: Path, source: str) -> list[Edge]:
    (tmp_path / "lib.rs").write_text(source, encoding="utf-8")
    return analyze_rust(tmp_path).edges


def _call(edges: list[Edge], name: str, line: int) -> Edge:
    """The one ``calls`` edge onto ``name`` recorded at ``line``."""
    (edge,) = [
        e for e in edges if e.edge_type == "calls" and e.line == line
        and e.dst.split(":")[-2].rpartition("..")[2].strip() == name
    ]
    return edge


def _assert_token(edge: Edge, source: str, name: str, line: int) -> None:
    """The edge's token is on ``line`` and the bytes there spell ``name``."""
    token_line, column = (edge.meta or {})["callee_token"]
    assert token_line == line
    text = source.splitlines()[token_line - 1].encode("utf-8")
    encoded = name.encode("utf-8")
    assert text[column:column + len(encoded)] == encoded
    assert text.count(encoded) == 1  # so the column is this token's, not another's


def test_each_stub_of_a_chain_states_its_own_token(tmp_path: Path) -> None:
    """Three links on an untyped receiver, one of them a turbofish. The line
    of all three is the line the chain starts on."""
    source = """\
fn run(v: &dyn Any) {
    v
        .alpha()
        .beta::<i32>()
        .gamma(1);
}
"""
    edges = _edges(tmp_path, source)
    for name, line in (("alpha", 3), ("beta", 4), ("gamma", 5)):
        edge = _call(edges, name, 2)
        assert not edge.is_resolved
        _assert_token(edge, source, name, line)


def test_a_builder_chain_starting_with_a_path_call(tmp_path: Path) -> None:
    """Both links are bound in this file: the path call and the method."""
    source = BUILDER + """\
fn mk() {
    Foo::new()
        .with_x(1);
}
"""
    edges = _edges(tmp_path, source)
    for name, line in (("new", 8), ("with_x", 9)):
        edge = _call(edges, name, 8)
        assert edge.is_resolved
        _assert_token(edge, source, name, line)


def test_a_self_path_call_names_its_last_segment(tmp_path: Path) -> None:
    edges = _edges(tmp_path, BUILDER)
    _assert_token(_call(edges, "new", 5), BUILDER, "new", 5)


def test_a_path_over_two_lines_names_its_last_segment(tmp_path: Path) -> None:
    """Bound through a type with arguments, and a stub of another crate's
    function."""
    source = BUILDER + """\
fn mk() {
    Foo::<i32>
        ::new();
    other::
        connect();
}
"""
    edges = _edges(tmp_path, source)
    _assert_token(_call(edges, "new", 8), source, "new", 9)
    _assert_token(_call(edges, "connect", 10), source, "connect", 11)


def test_a_call_bound_to_a_trait_declaration(tmp_path: Path) -> None:
    source = """\
trait Backend { fn draw_it(&self); }
struct One;
struct Two;
impl Backend for One { fn draw_it(&self) {} }
impl Backend for Two { fn draw_it(&self) {} }
fn run<B: Backend>(backend: B) {
    backend
        .draw_it();
}
"""
    edge = _call(_edges(tmp_path, source), "draw_it", 7)
    assert edge.is_resolved
    _assert_token(edge, source, "draw_it", 8)


def test_a_one_line_call_has_its_token_on_its_line(tmp_path: Path) -> None:
    """A bare call bound here, one bound nowhere, and a method, each with
    arguments that go on below."""
    source = BUILDER + """\
fn free(x: i32) {}
fn mk(foo: Foo) {
    free(
        1,
    );
    outside(
        2,
    );
    foo.with_x(
        3,
    );
}
"""
    edges = _edges(tmp_path, source)
    for name, line in (("free", 9), ("outside", 12), ("with_x", 15)):
        edge = _call(edges, name, line)
        _assert_token(edge, source, name, line)


def test_the_column_counts_bytes(tmp_path: Path) -> None:
    """``"é😀"`` is 2 characters and 6 bytes."""
    source = """\
fn save() {}
fn run() {
    let s = "é😀"; save();
}
"""
    edge = _call(_edges(tmp_path, source), "save", 3)
    _assert_token(edge, source, "save", 3)
    assert (edge.meta or {})["callee_token"][1] == source.splitlines()[2].index("save") + 4


def test_a_callee_that_is_not_a_name_makes_no_edge(tmp_path: Path) -> None:
    """A call of a field's value or of a call's result writes no callee name,
    and the only edge is the inner call's."""
    source = """\
fn make() -> fn() { make }
struct S { hook: fn() }
fn run(s: S) {
    (s.hook)();
    make()();
}
"""
    calls = [e for e in _edges(tmp_path, source) if e.edge_type == "calls"]
    assert [e.line for e in calls] == [5]
    _assert_token(calls[0], source, "make", 5)


def test_a_spawned_task_has_no_token(tmp_path: Path) -> None:
    """The edge reaches the ARGUMENT of the spawn; the call's name token is
    ``spawn``, also when the task has that name."""
    source = """\
fn task() {}
fn spawn() {}
fn run() {
    tokio::spawn(task);
    tokio::spawn(spawn);
}
"""
    edges = _edges(tmp_path, source)
    for name, line in (("task", 4), ("spawn", 5)):
        edge = _call(edges, name, line)
        assert edge.evidence_type == "async_spawn"
        assert "callee_token" not in (edge.meta or {})


def test_an_alias_in_an_external_call_is_not_the_callee_s_name(tmp_path: Path) -> None:
    """``use other::fetch as get_it``: the edge says ``fetch``, the token says
    ``get_it``."""
    source = """\
use other::fetch as get_it;
fn run() {
    get_it();
}
"""
    edge = _call(_edges(tmp_path, source), "fetch", 3)
    assert "callee_token" not in (edge.meta or {})


def test_a_construction_has_no_token(tmp_path: Path) -> None:
    """``instantiates`` is not ``calls``: a tuple struct, a struct expression."""
    source = """\
struct Wrapper(i32);
struct Point { x: i32 }
fn mk() {
    Wrapper(1);
    Point { x: 1 };
}
"""
    built = [e for e in _edges(tmp_path, source) if e.edge_type == "instantiates"]
    assert [e.line for e in built] == [4, 5]
    assert not any("callee_token" in (e.meta or {}) for e in built)


def test_a_call_in_a_macro_body_has_no_token(tmp_path: Path) -> None:
    """A macro body is flat tokens with no call expression in it."""
    source = """\
fn helper() -> i32 { 1 }
fn run() {
    assert_eq!(helper(), 1);
}
"""
    edge = _call(_edges(tmp_path, source), "helper", 3)
    assert "callee_token" not in (edge.meta or {})
