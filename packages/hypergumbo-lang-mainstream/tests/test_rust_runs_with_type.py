# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/rust.py
"""A method the language runs on values of its type carries ``runs_with_type``.

``impl Drop for T { fn drop }`` runs when a ``T`` is destroyed, ``impl Add for
T { fn add }`` for ``a + b``, ``impl From<u8> for T { fn from }`` for
``T::from`` / ``.into()``, and ``impl Debug for T { fn fmt }`` when code
outside the tree formats a ``T``. No call expression of the tree names any of
them, so no call edge lands on them. The fact comes from the trait the ``impl``
header names, and only when the run declares no trait of that name (the same
lookup that decides the ``implements`` edge): an impl of a trait of the tree is
reached through the trait (``dispatches_to``), and an inherent method is never
marked, whatever its name.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.rust import analyze_rust


def _methods(root: Path, files: dict[str, str]) -> dict[str, object]:
    """``{method name: runs_with_type or None}`` over every method of the run."""
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    result = analyze_rust(root)
    return {
        s.name: (s.meta or {}).get("runs_with_type")
        for s in result.symbols if s.kind == "method"
    }


def _one_impl(tmp_path: Path, header: str, body: str) -> dict[str, object]:
    return _methods(tmp_path, {"lib.rs": f"pub struct T(u8);\n{header} {{ {body} }}\n"})


def test_drop_is_a_destructor(tmp_path: Path) -> None:
    methods = _one_impl(tmp_path, "impl Drop for T", "fn drop(&mut self) {}")
    assert methods == {"T::drop": "destructor"}


@pytest.mark.parametrize("header, body", [
    ("impl std::ops::Add for T", "type Output = T; fn add(self, o: T) -> T { o }"),
    ("impl Sub<u8> for T", "type Output = T; fn sub(self, o: u8) -> T { self }"),
    ("impl Neg for T", "type Output = T; fn neg(self) -> T { self }"),
    ("impl Not for T", "type Output = T; fn not(self) -> T { self }"),
    ("impl Index<usize> for T", "type Output = u8; fn index(&self, i: usize) -> &u8 { &self.0 }"),
    ("impl core::ops::Deref for T", "type Target = u8; fn deref(&self) -> &u8 { &self.0 }"),
    ("impl RemAssign for T", "fn rem_assign(&mut self, o: T) {}"),
    ("impl ShlAssign<u8> for T", "fn shl_assign(&mut self, o: u8) {}"),
    ("impl PartialEq for T", "fn eq(&self, o: &T) -> bool { true }"),
    ("impl PartialOrd for T", "fn partial_cmp(&self, o: &T) -> Option<Ordering> { None }"),
    ("impl Ord for T", "fn cmp(&self, o: &T) -> Ordering { Ordering::Equal }"),
    ("impl FnOnce<()> for T", "type Output = (); extern \"rust-call\" fn call_once(self, a: ()) {}"),
])
def test_operator_traits(tmp_path: Path, header: str, body: str) -> None:
    methods = _one_impl(tmp_path, header, body)
    assert len(methods) == 1
    assert set(methods.values()) == {"operator"}


@pytest.mark.parametrize("header, body", [
    ("impl Into<u8> for T", "fn into(self) -> u8 { self.0 }"),
    ("impl TryInto<u16> for T", "type Error = (); fn try_into(self) -> Result<u16, ()> { Err(()) }"),
    ("impl AsRef<u8> for T", "fn as_ref(&self) -> &u8 { &self.0 }"),
    ("impl AsMut<u8> for T", "fn as_mut(&mut self) -> &mut u8 { &mut self.0 }"),
])
def test_conversion_traits(tmp_path: Path, header: str, body: str) -> None:
    methods = _one_impl(tmp_path, header, body)
    assert len(methods) == 1
    assert set(methods.values()) == {"conversion"}


@pytest.mark.parametrize("header, body", [
    ("impl fmt::Debug for T", "fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result { Ok(()) }"),
    ("impl std::fmt::Display for T", "fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result { Ok(()) }"),
    ("impl Clone for T", "fn clone(&self) -> T { T(self.0) }"),
    ("impl Hash for T", "fn hash<H: Hasher>(&self, h: &mut H) {}"),
    ("impl Iterator for T", "type Item = u8; fn next(&mut self) -> Option<u8> { None }"),
    ("impl Future for T", "type Output = (); fn poll(self: Pin<&mut Self>, c: &mut Context<'_>) -> Poll<()> { Poll::Ready(()) }"),
    ("impl Write for T", "fn write(&mut self, b: &[u8]) -> io::Result<usize> { Ok(0) }"),
    ("impl std::error::Error for T", "fn source(&self) -> Option<&(dyn Error + 'static)> { None }"),
    ("impl Wake for T", "fn wake(self: Arc<Self>) {}"),
    ("impl serde::Serialize for T", "fn serialize<S: Serializer>(&self, s: S) -> Result<S::Ok, S::Error> { todo!() }"),
    # Not std: the run declares no trait ``Service``, so the trait is not the tree's.
    ("impl tower::Service<u8> for T", "fn call(&mut self, r: u8) {}"),
    ("impl<B> hyper::body::Body for T", "fn is_end_stream(&self) -> bool { true }"),
])
def test_every_other_trait_the_run_does_not_declare(
    tmp_path: Path, header: str, body: str,
) -> None:
    methods = _one_impl(tmp_path, header, body)
    assert len(methods) == 1
    assert set(methods.values()) == {"trait_impl"}


@pytest.mark.parametrize("header, body", [
    ("impl Default for T", "fn default() -> T { T(0) }"),
    ("impl From<u8> for T", "fn from(v: u8) -> T { T(v) }"),
    ("impl TryFrom<u16> for T", "type Error = (); fn try_from(v: u16) -> Result<T, ()> { Err(()) }"),
    ("impl FromStr for T", "type Err = (); fn from_str(s: &str) -> Result<T, ()> { Err(()) }"),
    ("impl FromIterator<u8> for T", "fn from_iter<I: IntoIterator<Item = u8>>(i: I) -> T { T(0) }"),
    ("impl<'de> serde::Deserialize<'de> for T",
     "fn deserialize<D: serde::Deserializer<'de>>(d: D) -> Result<T, D::Error> { todo!() }"),
])
def test_a_trait_function_without_self_is_not_marked(
    tmp_path: Path, header: str, body: str,
) -> None:
    """It builds a value instead of running on one: that the type is
    constructed somewhere says nothing about whether it runs."""
    methods = _one_impl(tmp_path, header, body)
    assert len(methods) == 1
    assert set(methods.values()) == {None}


@pytest.mark.parametrize("header, body, value", [
    ("impl Into<u8> for T", "fn into(self) -> u8 { self.0 }", "conversion"),
    ("impl AsRef<u8> for T", "fn as_ref(&self) -> &u8 { &self.0 }", "conversion"),
    ("impl Future for T",
     "type Output = (); fn poll(self: Pin<&mut Self>, c: &mut Context<'_>) -> Poll<()> { Poll::Ready(()) }",
     "trait_impl"),
    ("impl Wake for T", "fn wake(self: Arc<Self>) {}", "trait_impl"),
    ("impl Iterator for T", "type Item = u8; fn next(mut self: &mut Self) -> Option<u8> { None }", "trait_impl"),
])
def test_every_form_of_self_is_a_receiver(
    tmp_path: Path, header: str, body: str, value: str,
) -> None:
    methods = _one_impl(tmp_path, header, body)
    assert set(methods.values()) == {value}


def test_only_the_receiving_functions_of_a_block_are_marked(tmp_path: Path) -> None:
    methods = _one_impl(
        tmp_path, "impl Iterator for T",
        "type Item = u8; fn next(&mut self) -> Option<u8> { None } "
        "fn helper() -> u8 { 0 }",
    )
    assert methods == {"T::next": "trait_impl", "T::helper": None}


def test_every_method_of_the_impl_block_is_marked(tmp_path: Path) -> None:
    methods = _one_impl(
        tmp_path, "impl Iterator for T",
        "type Item = u8; fn next(&mut self) -> Option<u8> { None } "
        "fn size_hint(&self) -> (usize, Option<usize>) { (0, None) }",
    )
    assert methods == {"T::next": "trait_impl", "T::size_hint": "trait_impl"}


def test_an_impl_of_a_trait_the_tree_declares_is_not_marked(tmp_path: Path) -> None:
    """The control for the trait_impl arm: the same header shape, with the
    trait declared in another file of the run."""
    methods = _methods(tmp_path, {
        "lib.rs": "mod svc;\npub struct T;\nimpl svc::Service for T { fn call(&self) {} }\n",
        "svc.rs": "pub trait Service { fn call(&self); }\n",
    })
    assert methods == {"T::call": None, "Service::call": None}


def test_a_tree_trait_named_like_a_std_one_is_the_trees(tmp_path: Path) -> None:
    """The run's own ``trait Error`` / ``trait Add``: a declaration of the tree,
    so the name says nothing about where the trait comes from."""
    methods = _methods(tmp_path, {"lib.rs": (
        "pub trait Error { fn code(&self) -> u8; }\n"
        "pub trait Add { fn add(&self); }\n"
        "pub struct T;\n"
        "impl Error for T { fn code(&self) -> u8 { 0 } }\n"
        "impl Add for T { fn add(&self) {} }\n"
    )})
    assert methods["T::code"] is None
    assert methods["T::add"] is None


def test_inherent_methods_are_not_marked_whatever_their_name(tmp_path: Path) -> None:
    """``impl T { fn eq / fmt / from }``: the name of a trait method on
    an inherent impl is no fact; the impl header names no trait."""
    methods = _methods(tmp_path, {"lib.rs": (
        "pub struct T;\n"
        "impl T {\n"
        "    pub fn eq(&self, o: &T) -> bool { true }\n"
        "    pub fn fmt(&self) -> String { String::new() }\n"
        "    pub fn from(v: u8) -> T { T }\n"
        "}\n"
    )})
    assert methods == {"T::eq": None, "T::fmt": None, "T::from": None}


def test_inherent_and_trait_drop_are_told_apart_by_position(tmp_path: Path) -> None:
    """Both ``T::drop`` symbols, read from the result list (the name dict above
    keeps one): only the one inside ``impl Drop for T`` is marked."""
    (tmp_path / "lib.rs").write_text(
        "pub struct T;\n"
        "impl T { pub fn drop(&mut self) {} }\n"
        "impl Drop for T { fn drop(&mut self) {} }\n"
    )
    result = analyze_rust(tmp_path)
    drops = sorted(
        (s.span.start_line, (s.meta or {}).get("runs_with_type"))
        for s in result.symbols if s.name == "T::drop"
    )
    assert drops == [(2, None), (3, "destructor")]


def test_trait_declarations_and_free_functions_are_not_marked(tmp_path: Path) -> None:
    methods = _methods(tmp_path, {"lib.rs": (
        "pub trait Shape { fn area(&self) -> u8 { 0 } fn eq(&self) -> bool; }\n"
        "pub fn drop(x: u8) {}\n"
    )})
    assert methods == {"Shape::area": None, "Shape::eq": None}
