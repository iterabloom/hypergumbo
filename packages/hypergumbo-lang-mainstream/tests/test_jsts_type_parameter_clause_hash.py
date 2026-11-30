# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
"""A TypeScript callable's own type-parameter clause is hashed, by position,
with its bounds (WI-pumut, stable-id v21).

Stable-id v16 hashed a declaration's own clause for Java, Groovy, Kotlin,
Scala, Swift and C# (``normalize_with_type_parameters``: each type parameter
written as its position ``$0`` in the clause and in the signature, the
clause in front), not for TypeScript. There a type parameter was hashed by
its NAME and its bound not at all, so:

- two interface method overloads that differ only in a bound
  (``f<T extends string>(x: T): T`` and ``f<T extends number>(x: T): T``)
  tied, split only by occurrence order;
- renaming ``T`` to ``U`` moved the id of every generic function, method,
  arrow and interface member.

TypeScript now takes the same path. A callable without a clause hashes what
it did. A type parameter's DEFAULT is hashed as its presence, not its type
(``<K = string>`` = ``<K = number>``, ``<K>`` != ``<K = string>``), as a value
parameter's default is (owner ruling 2026-11-23, v19; for type parameters,
orchestrator decision 2026-11-29). A class's own clause is not a method's (the method writes the class's
``T`` as written), as for the other six languages.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
from hypergumbo_lang_mainstream.js_ts import analyze_javascript


def _ids(root: Path, text: str, name: str) -> list[str]:
    """Pre-split stable ids of every symbol named ``name``, in source order,
    from ``a.ts`` (one file name for every case: the path is hashed)."""
    root.mkdir(parents=True)
    (root / "a.ts").write_text(text)
    found = sorted(
        (s for s in analyze_javascript(root).symbols if s.name == name),
        key=lambda s: (s.span.start_line, s.span.start_col),
    )
    assert found and all(s.stable_id for s in found), name  # reach
    return [s.stable_id or "" for s in found]


def test_bound_only_interface_overloads_are_apart(tmp_path: Path) -> None:
    ids = _ids(tmp_path / "r", (
        "interface I {\n  f<T extends string>(x: T): T;\n  f<T extends number>(x: T): T;\n}\n"
    ), "I.f")
    assert len(ids) == 2 and ids[0] != ids[1]


#: (case, declaration, the same with its type parameters renamed, name)
_RENAMED = [
    ("function", "function q<T>(x: T): T { return x }", "function q<U>(x: U): U { return x }", "q"),
    ("method", "class Z { m<T>(x: T): T { return x } }", "class Z { m<U>(x: U): U { return x } }", "Z.m"),
    ("interface-member", "interface I { g<T>(x: T): T }", "interface I { g<U>(x: U): U }", "I.g"),
    ("arrow", "const a = <T>(x: T): T => x", "const a = <U>(x: U): U => x", "a"),
    ("bounded", "function b<T extends Array<T>>(x: T) {}", "function b<U extends Array<U>>(x: U) {}", "b"),
]


@pytest.mark.parametrize(("case", "a", "b", "name"), _RENAMED, ids=[c[0] for c in _RENAMED])
def test_renaming_a_type_parameter_moves_no_id(
    tmp_path: Path, case: str, a: str, b: str, name: str,
) -> None:
    assert _ids(tmp_path / "a", a, name) == _ids(tmp_path / "b", b, name)


#: (case, declaration A, declaration B, name): A and B differ only in their
#: type-parameter clause.
_CLAUSE_ONLY = [
    ("bound", "function f<T extends A>(x: T) {}", "function f<T extends B>(x: T) {}", "f"),
    ("count", "function f<T>(x: number) {}", "function f<T, U>(x: number) {}", "f"),
    ("unbounded", "function f<T extends A>(x: T) {}", "function f<T>(x: T) {}", "f"),
    ("member-bound", "interface I { f<T extends A>(x: T): T }", "interface I { f<T extends B>(x: T): T }", "I.f"),
]


@pytest.mark.parametrize(("case", "a", "b", "name"), _CLAUSE_ONLY, ids=[c[0] for c in _CLAUSE_ONLY])
def test_the_clause_separates(tmp_path: Path, case: str, a: str, b: str, name: str) -> None:
    assert _ids(tmp_path / "a", a, name) != _ids(tmp_path / "b", b, name)


#: (case, declaration A, declaration B, name): one id.
_DEFAULT_ALIKE = [
    ("default-type-edited", "function f<K = string>(x: K) {}", "function f<K = number>(x: K) {}", "f"),
    ("default-names-a-parameter", "function f<T, U = T>(x: U) {}", "function f<A, B = A>(x: B) {}", "f"),
    ("member-default-edited", "interface I { f<K = string>(x: K): K }", "interface I { f<K = number>(x: K): K }", "I.f"),
    ("bounded-default-edited", "function f<K extends A = A>(x: K) {}", "function f<K extends A = B>(x: K) {}", "f"),
    # the type parameter of a function TYPE in a parameter's type, too
    ("function-type-default-edited", "function f(cb: <T = A>(d: T) => void) {}",
     "function f(cb: <T = B>(d: T) => void) {}", "f"),
]


@pytest.mark.parametrize(("case", "a", "b", "name"), _DEFAULT_ALIKE, ids=[c[0] for c in _DEFAULT_ALIKE])
def test_a_type_parameter_default_is_hashed_as_its_presence(
    tmp_path: Path, case: str, a: str, b: str, name: str,
) -> None:
    assert _ids(tmp_path / "a", a, name) == _ids(tmp_path / "b", b, name)


#: (case, declaration A, declaration B, name): two ids.
_DEFAULT_APART = [
    ("default-added", "function f<K>(x: K) {}", "function f<K = string>(x: K) {}", "f"),
    ("bound-with-default", "function f<K extends A = A>(x: K) {}", "function f<K extends B = A>(x: K) {}", "f"),
    ("default-on-the-other", "function f<T = A, U>(x: T) {}", "function f<T, U = A>(x: T) {}", "f"),
]


@pytest.mark.parametrize(("case", "a", "b", "name"), _DEFAULT_APART, ids=[c[0] for c in _DEFAULT_APART])
def test_a_default_present_or_absent_and_the_bound_separate(
    tmp_path: Path, case: str, a: str, b: str, name: str,
) -> None:
    assert _ids(tmp_path / "a", a, name) != _ids(tmp_path / "b", b, name)


def test_a_local_of_a_generic_callable_survives_a_rename(tmp_path: Path) -> None:
    """The callable's label in its locals' chain is what its id hashes, so a
    local does not move when the type parameter is renamed either."""
    a = _ids(tmp_path / "a", "function q<T>(x: T) { function h() {} }", "h")
    b = _ids(tmp_path / "b", "function q<U>(x: U) { function h() {} }", "h")
    assert a == b


def test_a_class_clause_is_not_the_methods(tmp_path: Path) -> None:
    """``class C<T> { m(x: T) }``: the method declares no clause; ``T`` is
    the class's and is hashed as written (renaming the class's ``T`` moves
    the method, as in the other six languages)."""
    a = _ids(tmp_path / "a", "class C<T> { m(x: T) {} }", "C.m")
    b = _ids(tmp_path / "b", "class C<U> { m(x: U) {} }", "C.m")
    assert a != b


def test_callables_without_a_clause_keep_their_ids(tmp_path: Path) -> None:
    """Pins read on the base arm (dev 1f7bc8914, scheme v20)."""
    root = tmp_path / "r"
    root.mkdir()
    (root / "a.ts").write_text(
        "function plain(x: number): string { return '' }\n"
        "interface J { g(x: number): void; p: string }\n"
        "class K { m(a: string) { function h() {} } }\n"
    )
    by = {s.name: s.stable_id for s in analyze_javascript(root).symbols}
    assert by["plain"] == STABLE_ID_PREFIX + "caf9dabbc6c2ef76"
    assert by["J.g"] == STABLE_ID_PREFIX + "044dc5f946b229dd"
    assert by["J.p"] == STABLE_ID_PREFIX + "9c4cc20b1eb28276"
    assert by["K.m"] == STABLE_ID_PREFIX + "46a654a0e4fc97e2"
    assert by["h"] == STABLE_ID_PREFIX + "e89f4b238469bfa8"
