# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/rust.py
"""Where an untyped Rust receiver came from (``receiver_origin``; ADR-0064 step 1).

The analyzer types a receiver from a call's result only one link deep, and its
return-type registry drops ``Self``, so a builder chain
(``SearcherBuilder::new().line_number(false).build().search(..)``) and a local
bound to such a chain reach the shared pass untyped. A method-call stub that
states nothing about its receiver now states where it came from:

* an inline call (``f().g()``, ``a.b().g()``, ``T::new().a().b()``), a chain
  nesting link by link, at most ``receiver_origin.DEPTH_CAP`` calls deep;
* a local bound by ``let`` with no written type to a call, through
  parentheses and ``&`` / ``&mut`` only. Not through ``?``, ``.unwrap()``,
  ``.expect()`` or ``.await``: those state no origin, so a wrapped value is
  never typed as its inner type;
* the binding in force at the use: a shadowing ``let`` replaces the earlier
  one from its end on, a ``let`` inside a block ended before the use does not
  count, and a closure parameter, ``for``, ``match`` or ``if let`` pattern of
  the name leaves the origin unknown, so none is stated.

The producing call is stated as a stub of it would state it (its callee, a
path call's qualifier, ``call_construct``), its own receiver by that
receiver's origin when it is a call's result and by the analyzer's type only
where the source writes the type, and the shared pass resolves it and reads its
declared return type. A stub the analyzer already types keeps its
``receiver_type_hint`` and states no origin; calls in macro token trees are
unchanged: the only receiver they are read with is ``self``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from _rust_shared_pass import analyze_and_link

from hypergumbo_core.ir import Edge
from hypergumbo_core.receiver_origin import DEPTH_CAP
from hypergumbo_lang_mainstream.rust import analyze_rust

_CARGO = '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n'

_SEARCHER = """\
pub struct Searcher;
impl Searcher {
    pub fn search(&self) -> u8 { 0 }
}
pub struct Builder;
impl Builder {
    pub fn new() -> Builder { Builder }
    pub fn line_number(&mut self, yes: bool) -> &mut Builder { self }
    pub fn me(self) -> Self { self }
    pub fn cast<T>(self) -> Self { self }
    pub fn finish(&self) -> Searcher { Searcher }
    pub fn tried(&self) -> Result<Builder, ()> { Ok(Builder) }
    pub fn maybe(&self) -> Option<Builder> { None }
    pub async fn later(&self) -> Builder { Builder }
    pub fn go(&self) -> u8 { 1 }
    pub fn search(&self) -> u8 { 2 }
    pub fn chain(&self) -> u8 { self.me_ref().go() }
    fn me_ref(&self) -> &Self { self }
}
"""


def _write(root: Path, app: str) -> Path:
    files = {
        "Cargo.toml": _CARGO,
        "src/lib.rs": "pub mod searcher;\npub mod app;\n",
        "src/searcher.rs": _SEARCHER,
        "src/app.rs": "use crate::searcher::Builder;\n\n" + app,
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _stubs(tmp_path: Path, app: str, caller: str, callee: str) -> list[Edge]:
    """The unresolved ``calls`` edges of ``caller`` naming ``callee``."""
    result = analyze_rust(_write(tmp_path, app))
    src = next(s.id for s in result.symbols if s.name == caller)
    return [
        e for e in result.edges
        if e.edge_type == "calls" and e.src == src and not e.is_resolved
        and (e.meta or {}).get("callee_name") == callee
    ]


def _origin(tmp_path: Path, app: str, caller: str = "run", callee: str = "go") -> Any:
    """The ``receiver_origin`` of the one stub ``callee`` in ``caller``."""
    (stub,) = _stubs(tmp_path, app, caller, callee)
    return (stub.meta or {}).get("receiver_origin")


def _bound(tmp_path: Path, app: str, caller: str = "run") -> list[str]:
    """Names of the targets the calls of ``caller`` reach, analyzer and shared pass."""
    result = analyze_and_link(_write(tmp_path, app))
    by_id = {s.id: s for s in result.symbols}
    src = next(s.id for s in result.symbols if s.name == caller)
    return sorted(
        by_id[e.dst].name for e in result.edges
        if e.edge_type == "calls" and e.src == src and e.is_resolved and e.dst in by_id
    )


#: ``Builder::new()`` as a producing call: a path call, its qualifier stated
#: as a qualifier.
_NEW_BUILDER = {"kind": "call", "callee": "new", "qualifier": "Builder"}
#: ``Builder::new().me()``: the receiver of ``me`` is a call's result, stated
#: by its own origin, never by the type the analyzer gives it.
_ME_ON_BUILDER = {"kind": "call", "callee": "me", "call_construct": "method",
                  "receiver": _NEW_BUILDER}


class TestInlineCalls:
    def test_a_chain_states_each_link(self, tmp_path: Path) -> None:
        app = "pub fn run() { Builder::new().line_number(false).finish().search(); }\n"
        assert _origin(tmp_path, app, callee="search") == {
            "kind": "call", "callee": "finish", "call_construct": "method",
            "receiver": {"kind": "call", "callee": "line_number", "call_construct": "method",
                         "receiver": _NEW_BUILDER},
        }

    def test_the_shared_pass_binds_the_chain(self, tmp_path: Path) -> None:
        """``line_number`` returns ``&mut Builder``, ``finish`` a ``Searcher``:
        ``search`` is ``Searcher``'s, not ``Builder``'s namesake."""
        app = "pub fn run() { Builder::new().line_number(false).finish().search(); }\n"
        assert _bound(tmp_path, app) == [
            "Builder::finish", "Builder::line_number", "Builder::new", "Searcher::search",
        ]

    def test_a_link_returning_self(self, tmp_path: Path) -> None:
        app = "pub fn run() { Builder::new().me().go(); }\n"
        assert _origin(tmp_path, app) == _ME_ON_BUILDER
        assert "Builder::go" in _bound(tmp_path, app)

    def test_a_turbofish_link(self, tmp_path: Path) -> None:
        """``.cast::<u8>()`` is the method ``cast``, its type arguments left out."""
        app = "pub fn run() { Builder::new().cast::<u8>().go(); }\n"
        assert _origin(tmp_path, app) == {
            "kind": "call", "callee": "cast", "call_construct": "method",
            "receiver": _NEW_BUILDER,
        }

    def test_self_dot_call(self, tmp_path: Path) -> None:
        """``self.me_ref().go()`` in ``impl Builder``: the producing call is on
        ``self``, stated with the impl's type as the analyzer states it."""
        result = analyze_and_link(_write(tmp_path, "pub fn run() {}\n"))
        by_id = {s.id: s for s in result.symbols}
        src = next(s.id for s in result.symbols if s.name == "Builder::chain")
        assert sorted(
            by_id[e.dst].name for e in result.edges
            if e.edge_type == "calls" and e.src == src and e.is_resolved
        ) == ["Builder::go", "Builder::me_ref"]
        (stub,) = [
            e for e in analyze_rust(tmp_path).edges
            if e.src == src and not e.is_resolved and e.edge_type == "calls"
        ]
        assert stub.meta["receiver_origin"] == {
            "kind": "call", "callee": "me_ref", "receiver_type_hint": "Builder",
            "call_construct": "method",
        }

    def test_a_typed_receiver_states_its_type_and_no_origin(self, tmp_path: Path) -> None:
        """Control: ``Builder::new().go()`` is typed by the analyzer."""
        app = "pub fn run() { Builder::new().go(); }\n"
        (stub,) = _stubs(tmp_path, app, "run", "go")
        assert stub.meta["receiver_type_hint"] == "Builder"
        assert "receiver_origin" not in stub.meta


class TestLocals:
    def test_a_local_bound_to_a_call(self, tmp_path: Path) -> None:
        app = "pub fn run() { let b = Builder::new().me(); b.go(); }\n"
        assert _origin(tmp_path, app) == _ME_ON_BUILDER
        assert "Builder::go" in _bound(tmp_path, app)

    def test_through_parentheses_and_a_reference(self, tmp_path: Path) -> None:
        app = (
            "pub fn run() {\n"
            "    let a = (Builder::new().me());\n    a.go();\n"
            "    let b = &Builder::new().me();\n    b.go();\n"
            "    let c = &mut (Builder::new().me());\n    c.go();\n"
            "}\n"
        )
        stubs = _stubs(tmp_path, app, "run", "go")
        assert [s.meta.get("receiver_origin") for s in stubs] == [_ME_ON_BUILDER] * 3

    def test_not_through_try_unwrap_expect_or_await(self, tmp_path: Path) -> None:
        """A wrapped value is never typed as its inner type: none states an origin.
        Each local is untyped (the analyzer's typing stops at a method call on
        a call), so each stub states nothing at all."""
        app = (
            "pub fn run() -> Result<(), ()> {\n"
            "    let a = Builder::new().me().tried()?;\n    a.go();\n"
            "    let b = Builder::new().me().maybe().unwrap();\n    b.go();\n"
            "    let c = Builder::new().me().maybe().expect(\"b\");\n    c.go();\n"
            "    Ok(())\n}\n"
            "pub async fn wait() {\n"
            "    let d = Builder::new().me().later().await;\n    d.go();\n"
            "}\n"
        )
        stubs = _stubs(tmp_path, app, "run", "go") + _stubs(tmp_path, app, "wait", "go")
        assert len(stubs) == 4
        assert [
            (s.meta.get("receiver_origin"), s.meta.get("receiver_type_hint")) for s in stubs
        ] == [(None, None)] * 4

    def test_an_inline_unwrap_states_no_origin(self, tmp_path: Path) -> None:
        app = "pub fn run() { Builder::new().me().maybe().unwrap().go(); }\n"
        (stub,) = _stubs(tmp_path, app, "run", "go")
        assert "receiver_origin" not in stub.meta

    def test_a_typed_let_states_no_origin(self, tmp_path: Path) -> None:
        """``let b: Builder = ..`` writes the type: the analyzer types ``b``."""
        app = "pub fn run() { let b: Builder = Builder::new().me(); b.go(); }\n"
        (stub,) = _stubs(tmp_path, app, "run", "go")
        assert stub.meta.get("receiver_type_hint") == "Builder"
        assert "receiver_origin" not in stub.meta

    def test_a_call_of_a_called_value_states_no_origin(self, tmp_path: Path) -> None:
        """``maker()().go()``: the producing call's callee is a value, not a
        name a stub could state."""
        app = (
            "fn maker() -> fn() -> Builder { Builder::new }\n"
            "pub fn run() { maker()().go(); }\n"
        )
        (stub,) = _stubs(tmp_path, app, "run", "go")
        assert "receiver_origin" not in stub.meta

    def test_a_let_of_no_call_states_no_origin(self, tmp_path: Path) -> None:
        app = "pub fn run(v: Vec<Builder>) { let b = v[0]; b.go(); let c; c = 1; c.go(); }\n"
        assert [s.meta.get("receiver_origin") for s in _stubs(tmp_path, app, "run", "go")] == [
            None, None,
        ]


class TestShadowing:
    def test_the_binding_in_force_is_the_last_before_the_use(self, tmp_path: Path) -> None:
        """``let x = ..me(); let x = x.finish(); x.search()``: the second ``x``
        is a ``Searcher``. Stating the first would bind ``Builder::search``."""
        app = (
            "pub fn run() {\n"
            "    let x = Builder::new().me();\n"
            "    let x = x.finish();\n"
            "    x.search();\n"
            "}\n"
        )
        assert _origin(tmp_path, app, callee="search") == {
            "kind": "call", "callee": "finish", "call_construct": "method",
            "receiver": _ME_ON_BUILDER,
        }
        assert "Searcher::search" in _bound(tmp_path, app)
        assert "Builder::search" not in _bound(tmp_path, app)

    def test_a_let_in_a_block_that_ended_does_not_count(self, tmp_path: Path) -> None:
        app = (
            "pub fn run() {\n"
            "    let x = Builder::new().me();\n"
            "    { let x = Builder::new().finish(); x.search(); }\n"
            "    x.go();\n"
            "}\n"
        )
        assert _origin(tmp_path, app) == _ME_ON_BUILDER

    def test_a_pattern_of_the_name_leaves_the_origin_unknown(self, tmp_path: Path) -> None:
        """A closure parameter, a ``for``, ``if let`` and ``match`` pattern
        bind the name between the ``let`` and the use: no origin. A
        destructuring ``let`` does too."""
        app = (
            "pub fn run(v: Vec<Builder>, o: Option<Builder>) {\n"
            "    let x = Builder::new().me();\n"
            "    v.iter().for_each(|x| { x.go(); });\n"
            "    for x in v.iter() { x.go(); }\n"
            "    if let Some(x) = o.as_ref() { x.go(); }\n"
            "    match o { Some(x) => { x.go(); } None => {} }\n"
            "    let (x, _y) = (Builder::new().me(), 1);\n"
            "    x.go();\n"
            "}\n"
        )
        stubs = _stubs(tmp_path, app, "run", "go")
        assert len(stubs) == 5
        assert [s.meta.get("receiver_origin") for s in stubs] == [None] * 5

    def test_the_control_without_a_pattern_states_the_origin(self, tmp_path: Path) -> None:
        """A closure, an ``if`` / ``while let`` / ``for`` / ``match`` that
        bind other names, around the use: the ``let`` outside is in force."""
        app = (
            "pub fn run(v: Vec<Builder>, o: Option<u8>, ok: bool) {\n"
            "    let x = Builder::new().me();\n"
            "    let z = 2;\n"
            "    v.iter().for_each(|y| { x.go(); });\n"
            "    if ok { x.go(); }\n"
            "    while let Some(y) = o { x.go(); }\n"
            "    for y in v.iter() { x.go(); }\n"
            "    match o { Some(y) => { x.go(); } None => {} }\n"
            "}\n"
        )
        assert [s.meta.get("receiver_origin") for s in _stubs(tmp_path, app, "run", "go")] == [
            _ME_ON_BUILDER,
        ] * 5

    def test_a_while_let_of_the_name(self, tmp_path: Path) -> None:
        app = (
            "pub fn run(o: Option<Builder>) {\n"
            "    let x = Builder::new().me();\n"
            "    while let Some(x) = o.as_ref() { x.go(); }\n"
            "}\n"
        )
        assert _origin(tmp_path, app) is None


class TestDepth:
    def test_a_chain_at_the_cap_is_stated_and_past_it_none(self, tmp_path: Path) -> None:
        # ``Builder::new()`` is a link too.
        at_cap = "Builder::new()" + ".me()" * (DEPTH_CAP - 1) + ".go()"
        past = "Builder::new()" + ".me()" * DEPTH_CAP + ".go()"
        app = f"pub fn run() {{ {at_cap}; }}\npub fn deep() {{ {past}; }}\n"
        (stated,) = _stubs(tmp_path, app, "run", "go")
        depth, origin = 0, stated.meta["receiver_origin"]
        while origin is not None:
            depth, origin = depth + 1, origin.get("receiver")
        assert depth == DEPTH_CAP
        (deep,) = _stubs(tmp_path, app, "deep", "go")
        assert "receiver_origin" not in deep.meta


class TestStatedAsAStubWouldBe:
    def test_the_producing_call_reads_as_its_own_stub(self, tmp_path: Path) -> None:
        """``b.other().go()`` with ``other`` declared in a file the caller's
        file does not declare: ``other`` is a stub too, and the origin of
        ``go``'s receiver states its facts, save its receiver: ``b`` is bound
        to a call, so it is stated by that call's origin, not by the type the
        analyzer's stub of ``other`` carries."""
        files_app = (
            "pub fn run() { let b = Builder::new(); b.other().go(); }\n"
        )
        root = _write(tmp_path, files_app)
        (root / "src" / "more.rs").write_text(
            "use crate::searcher::Builder;\n"
            "impl Builder { pub fn other(&self) -> Self { Builder } }\n",
        )
        (root / "src" / "lib.rs").write_text("pub mod searcher;\npub mod app;\npub mod more;\n")
        result = analyze_rust(root)
        src = next(s.id for s in result.symbols if s.name == "run")
        stubs = {
            e.meta["callee_name"]: e.meta for e in result.edges
            if e.src == src and not e.is_resolved and e.edge_type == "calls"
        }
        assert stubs["other"]["receiver_type_hint"] == "Builder"
        assert stubs["go"]["receiver_origin"] == {
            "kind": "call", "callee": stubs["other"]["callee_name"],
            "call_construct": stubs["other"]["call_construct"], "receiver": _NEW_BUILDER,
        }

    def test_a_path_call_and_a_bare_call_as_producing_calls(self, tmp_path: Path) -> None:
        """``let a = &Builder::new();`` is not typed by the analyzer (a
        reference); ``let f = &make();`` neither: their origins state a path
        call with its qualifier and a bare call."""
        app = (
            "use crate::searcher::Searcher;\n"
            "fn make() -> Builder { Builder }\n"
            "pub fn run() {\n"
            "    let a = &Builder::new();\n    a.go();\n"
            "    let f = &make();\n    f.go();\n"
            "}\n"
        )
        stubs = _stubs(tmp_path, app, "run", "go")
        assert [s.meta.get("receiver_origin") for s in stubs] == [
            {"kind": "call", "callee": "new", "qualifier": "Builder"},
            {"kind": "call", "callee": "make"},
        ]


_STATEMENT = """\
pub struct Incomplete;
pub struct InsertStatement<T, U, Ret = ()> { t: T, u: U, ret: Ret }
impl Incomplete {
    pub fn values(self) -> InsertStatement<u8, u8> { todo!() }
}
pub trait ExecuteDsl: Sized {
    fn execute(query: Self, conn: u8) -> usize;
    fn boxed(self: Box<Self>) -> usize;
}
impl<T, U> ExecuteDsl for InsertStatement<T, U> {
    fn execute(query: Self, conn: u8) -> usize { 0 }
    fn boxed(self: Box<Self>) -> usize { 0 }
}
impl<T, U> InsertStatement<T, U> {
    pub fn returning(self) -> u8 { 0 }
    pub fn borrowed<'a>(&'a mut self) -> u8 { 0 }
}
"""


class TestAMethodCallRunsOnlyAFunctionTakingSelf:
    """``insert_into(t).values(v).execute(conn)`` in diesel runs
    ``RunQueryDsl::execute(self, ..)``; ``InsertStatement``'s own ``execute``
    in ``impl ExecuteDsl`` takes no ``self`` and is called only by its path.
    The analyzer records such an associated function as ``meta["static"]``,
    and the shared pass does not bind a method call to it."""

    def _root(self, tmp_path: Path, app: str) -> Path:
        files = {
            "Cargo.toml": _CARGO,
            "src/lib.rs": "pub mod stmt;\npub mod app;\n",
            "src/stmt.rs": _STATEMENT,
            "src/app.rs": "use crate::stmt::{Incomplete, InsertStatement, ExecuteDsl};\n\n" + app,
        }
        for rel, text in files.items():
            (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / rel).write_text(text)
        return tmp_path

    def test_an_associated_function_is_recorded_static(self, tmp_path: Path) -> None:
        result = analyze_rust(self._root(tmp_path, ""))
        static = sorted(
            (s.name, s.span.start_line) for s in result.symbols
            if (s.meta or {}).get("static") is True
        )
        # The trait's signature and the impl's function; nothing taking
        # ``self`` in any form, and no free function.
        assert static == [("ExecuteDsl::execute", 7), ("InsertStatement::execute", 11)]

    def test_a_method_call_does_not_bind_it(self, tmp_path: Path) -> None:
        app = "pub fn run(i: Incomplete) { i.values().execute(1); }\n"
        bound = analyze_and_link(self._root(tmp_path, app))
        by_id = {s.id: s.name for s in bound.symbols}
        src = next(s.id for s in bound.symbols if s.name == "run")
        reached = sorted(by_id.get(e.dst, e.dst) for e in bound.edges
                         if e.edge_type == "calls" and e.src == src and e.is_resolved)
        assert "InsertStatement::execute" not in reached
        assert "Incomplete::values" in reached

    def test_the_control_a_method_taking_self_binds(self, tmp_path: Path) -> None:
        app = "pub fn run(i: Incomplete) { i.values().returning(); i.values().borrowed(); }\n"
        bound = analyze_and_link(self._root(tmp_path, app))
        by_id = {s.id: s.name for s in bound.symbols}
        src = next(s.id for s in bound.symbols if s.name == "run")
        reached = sorted(by_id.get(e.dst, e.dst) for e in bound.edges
                         if e.edge_type == "calls" and e.src == src and e.is_resolved)
        assert "InsertStatement::returning" in reached
        assert "InsertStatement::borrowed" in reached

    def test_the_analyzers_own_bind_skips_an_associated_function(self, tmp_path: Path) -> None:
        """``d.hash(h)`` runs ``Hash::hash`` (derived), not ``Db::hash(data)``,
        an associated function declared in the same file: the analyzer's
        in-file bind on a typed receiver does not take it."""
        (tmp_path / "Cargo.toml").write_text(_CARGO)
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "lib.rs").write_text(
            "#[derive(Hash)] pub struct Db;\n"
            "impl Db {\n"
            "    pub fn hash(data: &[u8]) -> Db { Db }\n"
            "    pub fn go(&self) -> u8 { 0 }\n"
            "}\n"
            "pub fn run<H: std::hash::Hasher>(d: &Db, h: &mut H) { d.hash(h); d.go(); }\n"
        )
        result = analyze_rust(tmp_path)
        by_id = {s.id: s.name for s in result.symbols}
        src = next(s.id for s in result.symbols if s.name == "run")
        reached = sorted(by_id[e.dst] for e in result.edges
                         if e.edge_type == "calls" and e.src == src and e.is_resolved
                         and e.dst in by_id)
        assert reached == ["Db::go"]


    def test_the_analyzers_trait_bind_skips_an_associated_function(self, tmp_path: Path) -> None:
        """``q.mk(1)`` on a receiver of no tree type, ``mk`` declared by one
        trait only: the analyzer binds the trait's declaration, but not one
        that takes no ``self`` (control: ``go``, which does)."""
        (tmp_path / "Cargo.toml").write_text(_CARGO)
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "lib.rs").write_text(
            "pub trait Mk { fn mk(x: u8) -> Self; fn go(&self) -> u8; }\n"
            "pub struct A; pub struct B;\n"
            "impl Mk for A { fn mk(x: u8) -> Self { A } fn go(&self) -> u8 { 0 } }\n"
            "impl Mk for B { fn mk(x: u8) -> Self { B } fn go(&self) -> u8 { 1 } }\n"
            "pub fn run<Q: Mk>(q: Q) { q.mk(1); q.go(); }\n"
        )
        result = analyze_rust(tmp_path)
        by_id = {s.id: s.name for s in result.symbols}
        src = next(s.id for s in result.symbols if s.name == "run")
        reached = sorted(by_id[e.dst] for e in result.edges
                         if e.edge_type == "calls" and e.src == src and e.is_resolved
                         and e.dst in by_id)
        assert reached == ["Mk::go"]

_WRAPPED = """\
pub struct Conn { pub n: u8 }
impl Conn { pub fn iter(&self) -> Rows { Rows } }
pub struct Rows;
impl Rows { pub fn count(&self) -> usize { 0 } pub fn me(&self) -> Rows { Rows } }
pub struct Holder { pub conn: Conn }
pub fn open() -> Option<Conn> { None }
pub fn tried() -> Result<Conn, ()> { Err(()) }
pub fn holder() -> Holder { Holder { conn: Conn { n: 0 } } }
"""


class TestAHintIsStatedOnlyWhereTheTypeIsWritten:
    """Inside an origin, a producing call's own receiver is stated by its own
    origin when it is a call's result, and by the analyzer's type only when
    the source writes that type. The analyzer's return-type registry unwraps
    ``Option`` / ``Result`` with no ``?`` written: ``open().iter()`` is typed
    ``Conn::iter`` there, and an origin carrying that hint would bind
    ``Rows::count`` for ``open().iter().count()``, which runs
    ``Option::iter`` and ``Iterator::count``."""

    def _root(self, tmp_path: Path, app: str) -> Path:
        files = {
            "Cargo.toml": _CARGO,
            "src/lib.rs": "pub mod m;\npub mod app;\n",
            "src/m.rs": _WRAPPED,
            "src/app.rs": "use crate::m::*;\n\n" + app,
        }
        for rel, text in files.items():
            (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / rel).write_text(text)
        return tmp_path

    def _count(self, tmp_path: Path, app: str) -> tuple[Any, list[str]]:
        """The origin stated for ``count``, and what the calls of ``run`` reach."""
        root = self._root(tmp_path, app)
        (stub,) = [
            e for e in analyze_rust(root).edges
            if e.edge_type == "calls" and not e.is_resolved
            and (e.meta or {}).get("callee_name") == "count"
        ]
        linked = analyze_and_link(root)
        by_id = {s.id: s.name for s in linked.symbols}
        src = next(s.id for s in linked.symbols if s.name == "run")
        reached = sorted(by_id.get(e.dst, e.dst) for e in linked.edges
                         if e.edge_type == "calls" and e.src == src and e.is_resolved)
        return (stub.meta or {}).get("receiver_origin"), reached

    def test_an_inline_wrapped_result_is_stated_by_its_origin(self, tmp_path: Path) -> None:
        origin, reached = self._count(tmp_path, "pub fn run() -> usize { open().iter().count() }\n")
        assert origin == {"kind": "call", "callee": "iter", "call_construct": "method",
                          "receiver": {"kind": "call", "callee": "open"}}
        assert "Rows::count" not in reached

    def test_a_local_bound_through_try_is_stated_by_nothing(self, tmp_path: Path) -> None:
        """``c`` is typed by the analyzer through ``?`` (its own stubs keep
        that typing); inside an origin it is stated by nothing."""
        app = "pub fn run() -> Result<usize, ()> { let c = tried()?; Ok(c.iter().me().count()) }\n"
        origin, _ = self._count(tmp_path, app)
        assert origin is None

    def test_a_field_of_a_call_bound_local_is_stated_by_nothing(self, tmp_path: Path) -> None:
        app = "pub fn run() -> usize { let h = holder(); h.conn.iter().me().count() }\n"
        origin, _ = self._count(tmp_path, app)
        assert origin is None

    def test_written_types_are_stated(self, tmp_path: Path) -> None:
        """A parameter (with ``mut``), a ``let x: T``, a struct literal and a
        field of a parameter write the type: the analyzer's hint is stated
        for the innermost link, and the pass binds ``Rows::count``."""
        stated = {"kind": "call", "callee": "me", "call_construct": "method",
                  "receiver": {"kind": "call", "callee": "iter", "call_construct": "method",
                               "receiver_type_hint": "Conn"}}
        for app in (
            "pub fn run(c: Conn) -> usize { c.iter().me().count() }\n",
            "pub fn run(mut c: Conn) -> usize { c.iter().me().count() }\n",
            "pub fn run() -> usize { let c: Conn = open().unwrap(); c.iter().me().count() }\n",
            "pub fn run() -> usize { let c = Conn { n: 1 }; c.iter().me().count() }\n",
            "pub fn run(h: Holder) -> usize { h.conn.iter().me().count() }\n",
        ):
            origin, reached = self._count(tmp_path, app)
            assert origin == stated, app
            assert "Rows::count" in reached, app

    def test_a_destructured_parameter_is_not_told(self, tmp_path: Path) -> None:
        app = "pub fn run((c, _n): (Conn, u8)) -> usize { c.iter().me().count() }\n"
        origin, _ = self._count(tmp_path, app)
        assert origin is None
