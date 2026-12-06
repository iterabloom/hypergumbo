# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/rust.py
"""A Rust function's declared return type, as the source writes it, on its symbol.

``Symbol.meta["return_type"]`` is the type as written, type arguments kept, for
every producer (ADR-0064 step 1, ruling 3): readers strip what they do not
want. The Rust analyzer reads it from the declaration's ``return_type`` field
NODE, never from ``Symbol.signature``: a reference, a lifetime, a path,
``Self``, a wrapper, ``impl Trait`` all stand as written. A function that
writes no return type, or writes ``()``, has no key: it returns nothing a
receiver could be.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.rust import analyze_rust

_CARGO = '[package]\nname = "app"\nversion = "0.1.0"\nedition = "2021"\n'

_LIB = """\
pub mod a { pub struct Foo; }
pub struct SearcherBuilder;
pub struct Error;
impl SearcherBuilder {
    pub fn line_number(&mut self, yes: bool) -> &mut SearcherBuilder { self }
    pub fn me(self) -> Self { self }
    pub fn borrowed<'a>(&'a self) -> &'a SearcherBuilder { self }
    pub fn foo(&self) -> crate::a::Foo { crate::a::Foo }
    pub fn tried(&self) -> Result<crate::a::Foo, Error> { Ok(crate::a::Foo) }
    pub fn items(&self) -> impl Iterator<Item = u8> { Vec::new().into_iter() }
    pub fn nothing(&self) {}
    pub fn unit(&self) -> () {}
}
pub trait Make {
    fn make(&self) -> Self;
    fn made(&self) -> Box<dyn Make> { todo!() }
}
extern "C" {
    fn now() -> u64;
}
pub fn free() -> (u8, u8) { (1, 2) }
"""


def _return_types(tmp_path: Path) -> dict[str, object]:
    (tmp_path / "Cargo.toml").write_text(_CARGO)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").write_text(_LIB)
    result = analyze_rust(tmp_path)
    return {
        s.name: (s.meta or {}).get("return_type", "<none>")
        for s in result.symbols if s.kind in ("function", "method")
    }


def test_the_return_type_is_the_type_node_as_written(tmp_path: Path) -> None:
    written = _return_types(tmp_path)
    # Reach: every callable of the fixture is a symbol.
    assert set(written) == {
        "SearcherBuilder::line_number", "SearcherBuilder::me", "SearcherBuilder::borrowed",
        "SearcherBuilder::foo", "SearcherBuilder::tried", "SearcherBuilder::items",
        "SearcherBuilder::nothing", "SearcherBuilder::unit", "Make::make", "Make::made",
        "now", "free",
    }
    assert written["SearcherBuilder::line_number"] == "&mut SearcherBuilder"
    assert written["SearcherBuilder::me"] == "Self"
    assert written["SearcherBuilder::borrowed"] == "&'a SearcherBuilder"
    assert written["SearcherBuilder::foo"] == "crate::a::Foo"
    assert written["SearcherBuilder::tried"] == "Result<crate::a::Foo, Error>"
    assert written["SearcherBuilder::items"] == "impl Iterator<Item = u8>"
    # A bodiless trait method, a default-bodied one, an extern function and a
    # free function write theirs the same way.
    assert written["Make::make"] == "Self"
    assert written["Make::made"] == "Box<dyn Make>"
    assert written["now"] == "u64"
    assert written["free"] == "(u8, u8)"


def test_no_written_return_type_and_unit_write_no_key(tmp_path: Path) -> None:
    """Control: nothing is invented for a function that returns nothing."""
    written = _return_types(tmp_path)
    assert written["SearcherBuilder::nothing"] == "<none>"
    assert written["SearcherBuilder::unit"] == "<none>"
