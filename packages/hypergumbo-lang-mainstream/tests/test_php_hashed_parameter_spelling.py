# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/php.py
"""Three PHP spellings that hashed apart and mean one declaration (WI-sikih,
scheme v21).

- An untyped parameter ``$x`` hashed its NAME: renaming it moved the id of
  the callable, while a typed ``int $x`` hashes its type alone. PHP gives an
  untyped parameter the type ``mixed``, and it is hashed as ``mixed`` now:
  ``f($x)``, ``f($y)`` and ``f(mixed $x)`` are one id, and the parameter
  count stays in the text (``f()`` is another). An untyped ``&$x`` and
  ``...$xs`` keep the marks they hashed (``&``, ``...``).
- ``?T`` and ``T|null`` (or ``null|T``) are one type, and hashed as three
  texts. The sugar is canonical: a two-member union of a single type and
  ``null`` hashes as ``?T``, in a parameter and in a return type. A wider
  union (``A|B|null``) and a DNF member (``(A&B)|null``) have no ``?``
  spelling and are kept.
- A method or property with no visibility modifier is public, and hashed
  the empty slot while ``public`` hashed ``public``. It hashes ``public``
  now (the direction that moves the fewer: a class constant keeps its own
  rule, empty for public, and a top-level function has no visibility).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.php import analyze_php, normalize_php_signature


def _symbols(root: Path, text: str) -> dict[str, Symbol]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.php").write_text(text)
    return {s.name: s for s in analyze_php(root).symbols if s.kind != "file"}


def _method_id(root: Path, member: str) -> str | None:
    found = _symbols(root, f"<?php\nnamespace App;\nclass K {{\n    {member}\n}}\n")
    return next(s.stable_id for n, s in found.items() if n.startswith("K."))


def test_an_untyped_parameter_hashes_no_name(tmp_path: Path) -> None:
    first = _method_id(tmp_path / "a", "public function f($x, int $n) {}")
    assert first is not None
    assert _method_id(tmp_path / "b", "public function f($renamed, int $n) {}") == first
    assert _method_id(tmp_path / "c", "public function f(mixed $x, int $n) {}") == first
    # Control: a type is still hashed, and so is the parameter count.
    assert _method_id(tmp_path / "d", "public function f(string $x, int $n) {}") != first
    assert _method_id(tmp_path / "e", "public function f(int $n) {}") != first
    assert normalize_php_signature("($x, $y)") == "(mixed,mixed)"
    # The marks of an untyped by-reference or variadic parameter, as before.
    assert normalize_php_signature("(&$x, ...$xs)") == "(&,...)"


def test_a_nullable_type_has_one_spelling(tmp_path: Path) -> None:
    sugar = _method_id(tmp_path / "a", "public function f(?int $x): ?string {}")
    for i, spelled in enumerate((
        "public function f(int|null $x): string|null {}",
        "public function f(null|int $x): NULL|string {}",
        "public function f(int | null $x): ?string {}",
    )):
        assert _method_id(tmp_path / f"s{i}", spelled) == sugar, spelled
    assert normalize_php_signature("(int|null $x, \\App\\User|null &$u): null|Foo") == (
        normalize_php_signature("(?int $x, ?\\App\\User &$u): ?Foo"))
    # Control: not a two-member union with null, so no ``?`` spelling.
    assert normalize_php_signature("(int|string|null $x)") != normalize_php_signature(
        "(?int $x)")
    assert normalize_php_signature("((A&B)|null $x)") == "((A&B)|null)"
    assert normalize_php_signature("(int|string $x)") == "(int|string)"
    assert _method_id(tmp_path / "n", "public function f(int $x): ?string {}") != sugar


def test_no_modifier_is_public(tmp_path: Path) -> None:
    assert _method_id(tmp_path / "a", "function f(int $x) {}") == _method_id(
        tmp_path / "b", "public function f(int $x) {}")
    assert _method_id(tmp_path / "c", "static function f(int $x) {}") == _method_id(
        tmp_path / "d", "public static function f(int $x) {}")
    assert _method_id(tmp_path / "e", "var $q;") == _method_id(tmp_path / "f", "public $q;")
    # Control: another visibility is another id; a constant keeps its rule.
    assert _method_id(tmp_path / "g", "function f(int $x) {}") != _method_id(
        tmp_path / "h", "private function f(int $x) {}")
    assert _method_id(tmp_path / "i", "const C = 1;") == _method_id(
        tmp_path / "j", "public const C = 1;")
    # An interface method written with no modifier is the public one.
    iface = _symbols(tmp_path / "k", "<?php\ninterface I { function m(int $x); }\n")
    public = _symbols(tmp_path / "l", "<?php\ninterface I { public function m(int $x); }\n")
    assert iface["I.m"].stable_id == public["I.m"].stable_id


def test_a_top_level_function_hashes_no_visibility(tmp_path: Path) -> None:
    # Control: a function has no modifier to read; its slot stays empty, so
    # its id is the one it had (pinned by the value it hashes).
    from hypergumbo_core.analyze.base import make_file_stable_id, make_typed_stable_id
    found = _symbols(tmp_path / "a", "<?php\nnamespace App;\nfunction g(int $x) {}\n")
    assert found["g"].stable_id == make_typed_stable_id(
        "function", "(int)", "", name="g", qualified_name="App\\g",
        file_stable_id=make_file_stable_id("php", "a.php"),
    )
