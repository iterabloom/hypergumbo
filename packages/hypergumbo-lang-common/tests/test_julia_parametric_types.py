# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/julia.py
"""A parametric or subtyped type head still names its type.

``struct Para{T}`` and ``abstract type AbsP{T} <: Shape end`` write the
type's name inside a ``parametrized_type_expression`` (and a
``binary_expression`` for ``<:``), not as the type head's own identifier, so
the struct, its fields and the abstract type emitted nothing. The name is now
read the way the file's declared-type set already read it
(``_julia_type_head_name``). (history: WI-rivin part 4)
"""
from pathlib import Path

from hypergumbo_lang_common.julia import analyze_julia

SOURCE = """\
module M
abstract type Shape end
abstract type AbsP{T} <: Shape end
abstract type Sized <: Shape end
struct Plain
    a::Int
end
struct Para{T}
    x::T
    y::Int
end
mutable struct Sub{T<:Real, S} <: AbsP{T}
    v::Vector{T}
    w
end
struct Circle <: Shape
    r::Float64
end
end
"""


def _symbols(tmp_path: Path) -> list:
    (tmp_path / "f.jl").write_text(SOURCE)
    return analyze_julia(tmp_path).symbols


def test_parametric_structs_are_emitted(tmp_path: Path) -> None:
    structs = {s.name: s for s in _symbols(tmp_path) if s.kind == "struct"}
    # Controls: a plain struct and a subtyped one were emitted before.
    assert {"Plain", "Circle"} <= set(structs)
    assert {"Para", "Sub"} <= set(structs)
    assert structs["Para"].span.start_line == 8
    assert structs["Sub"].span.start_line == 12
    assert structs["Para"].stable_id != structs["Sub"].stable_id


def test_parametric_struct_fields_are_emitted(tmp_path: Path) -> None:
    fields = sorted(
        (s.name, s.span.start_line) for s in _symbols(tmp_path) if s.kind == "field"
    )
    names = [name for name, _ in fields]
    # Control: the plain struct's field.
    assert any(name.endswith("a") for name in names), fields
    assert [line for _, line in fields if line in (9, 10, 13, 14)] == [9, 10, 13, 14]


def test_parametric_and_subtyped_abstract_types_are_emitted(tmp_path: Path) -> None:
    abstract = {s.name: s.span.start_line for s in _symbols(tmp_path) if s.kind == "abstract"}
    assert abstract == {"Shape": 2, "AbsP": 3, "Sized": 4}


def test_a_parametric_subtype_is_named_by_itself_not_its_supertype(
    tmp_path: Path,
) -> None:
    """``struct A{T} <: B`` was named ``B`` (the first identifier of the
    ``<:`` expression), and its field ``B.x``. Control: ``struct C <: B``."""
    (tmp_path / "f.jl").write_text(
        "module M\nabstract type B end\nstruct A{T} <: B\n    x::T\nend\n"
        "struct C <: B\n    y::Int\nend\nend\n"
    )
    got = sorted(
        (s.kind, s.name, s.span.start_line)
        for s in analyze_julia(tmp_path).symbols if s.kind in ("struct", "field")
    )
    assert got == [
        ("field", "A.x", 4), ("field", "C.y", 7),
        ("struct", "A", 3), ("struct", "C", 6),
    ]
