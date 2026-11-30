# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
"""A C++ parameter type spelled through a using-declaration hashes as the
type it names (WI-korur, decision C10).

``using std::string; void f(string s)`` and ``void f(std::string s)``
declare one function, and hashed apart: the parameter type was hashed as
written, so adding or removing the using-declaration moved the id. The
hashed types are now written through the file's using-declarations
(``FileTypeNames``, the rule C#, Java and Rust hash with since v17): a
name a ``using a::b;`` binds is hashed as ``a::b``. What the file shows
(``meta["parameters"]``, the signature) is unchanged.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.cpp import analyze_cpp


def _fn(root: Path, text: str):  # type: ignore[no-untyped-def]
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.cpp").write_text(text)
    return next(s for s in analyze_cpp(root).symbols if s.name == "f")


def test_a_using_declared_type_hashes_as_its_path(tmp_path: Path) -> None:
    short = _fn(tmp_path / "s", "#include <string>\nusing std::string;\nvoid f(string s) {}\n")
    full = _fn(tmp_path / "q", "#include <string>\nvoid f(std::string s) {}\n")
    assert short.stable_id == full.stable_id
    assert short.meta["parameters"][0]["type"] == "string"  # shown as written


def test_an_unbound_name_and_a_using_directive_hash_as_written(tmp_path: Path) -> None:
    """Control: ``using namespace std;`` binds no one name; a name nothing
    binds is a different type from ``std::string``."""
    directive = _fn(tmp_path / "d", "using namespace std;\nvoid f(string s) {}\n")
    bare = _fn(tmp_path / "b", "void f(string s) {}\n")
    full = _fn(tmp_path / "q", "void f(std::string s) {}\n")
    assert directive.stable_id == bare.stable_id != full.stable_id
    nested = _fn(tmp_path / "n", "using namespace a::b;\nvoid f(b::X x) {}\n")
    unopened = _fn(tmp_path / "u", "void f(b::X x) {}\n")
    assert nested.stable_id == unopened.stable_id


def test_a_callable_that_declares_no_parameters_is_hashed_as_it_was() -> None:
    """Control: no ``meta`` (a definition whose declarator holds no
    parameter list) passes through untouched."""
    from hypergumbo_lang_mainstream.cpp import _cpp_hashed_parameters

    assert _cpp_hashed_parameters(None) is None
    assert _cpp_hashed_parameters({"other": 1}) == {"other": 1}
