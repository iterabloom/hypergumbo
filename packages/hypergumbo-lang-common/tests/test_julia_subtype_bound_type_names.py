# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/julia.py
"""``Vector{<:T}`` is written through the imports as ``Vector{T}`` is.

The shared name-chain rewrite skips a name that follows ``:``, so the bound
of ``<:T`` (no space) was hashed as written: under ``import Foo: T``,
``f(x::Vector{<:T})`` and ``f(x::Vector{<:Foo.T})`` hashed apart while
``Vector{T}`` and ``Vector{Foo.T}`` hash alike. (history: WI-zagon part 3,
stable-id scheme v21)
"""
from pathlib import Path

from hypergumbo_lang_common.julia import analyze_julia


def _f(tmp_path: Path, sub: str, param: str):
    root = tmp_path / sub
    root.mkdir()
    (root / "m.jl").write_text(f"module M\nimport Foo: T\nf(x::{param}) = 1\nend\n")
    return next(s for s in analyze_julia(root).symbols if s.name == "f" and s.kind == "function")


def test_a_bound_after_subtype_is_written_through_the_imports(tmp_path: Path) -> None:
    bare = _f(tmp_path, "a", "Vector{<:T}")
    qualified = _f(tmp_path, "b", "Vector{<:Foo.T}")
    spaced = _f(tmp_path, "c", "Vector{<: T}")
    assert bare.stable_id == qualified.stable_id == spaced.stable_id
    # The parameter's type is recorded as written.
    assert bare.meta["parameters"][0]["type"] == "Vector{<:T}"


def test_controls(tmp_path: Path) -> None:
    # Without ``<:`` the two already folded; a different bound stays apart.
    assert _f(tmp_path, "a", "Vector{T}").stable_id == _f(tmp_path, "b", "Vector{Foo.T}").stable_id
    assert _f(tmp_path, "c", "Vector{<:T}").stable_id != _f(tmp_path, "d", "Vector{<:Real}").stable_id
    assert _f(tmp_path, "e", "Vector{<:T}").stable_id != _f(tmp_path, "f", "Vector{T}").stable_id


def test_a_field_bound_too(tmp_path: Path) -> None:
    def field(sub: str, ftype: str):
        root = tmp_path / sub
        root.mkdir()
        (root / "m.jl").write_text(
            f"module M\nimport Foo: T\nstruct S\n    v::{ftype}\nend\nend\n"
        )
        return next(s for s in analyze_julia(root).symbols if s.kind == "field")
    assert field("a", "Vector{<:T}").stable_id == field("b", "Vector{<:Foo.T}").stable_id
