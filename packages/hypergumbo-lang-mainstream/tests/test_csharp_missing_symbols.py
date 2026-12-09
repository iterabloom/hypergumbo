# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/csharp.py
"""WI-lusof (no-bump half): C# declarations that had no symbol, and the
halves of one partial declaration in one file that had two.

- A ``partial`` type or member declared in two places of ONE file is one
  symbol: both halves minted one stable id (same kind, name and chain) and
  only the occurrence split told them apart. The first half is kept, with the
  id it had; a call in another half's body is credited to it.
- A delegate, a local function, a positional record's parameter (its
  property) and a field-like event each get a symbol. A local function's
  scope chain names the member it is local to (name and hashed signature,
  an accessor by its keyword), so the locals of two overloads do not tie.

Tests run the analyzer itself (``analyze_csharp``, before the pipeline's
occurrence split) on source text.
"""

from pathlib import Path

from hypergumbo_core import resolved_by
from hypergumbo_lang_mainstream.csharp import analyze_csharp


def _analyze(tmp_path: Path, files: dict[str, str]):
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    return analyze_csharp(tmp_path)


def _named(result, name: str, kind: str | None = None):
    return [s for s in result.symbols if s.name == name and (kind is None or s.kind == kind)]


# ------------------------------------------------------------------ partial

_PARTIAL = """namespace N {
  interface IA {}
  interface IB {}
  partial class P : IA {
    partial void M(int x);
    void Keep() { }
  }
  partial class P : IB {
    partial void M(int x) { Helper(); }
    void Helper() { }
  }
}
"""


def test_partial_halves_in_one_file_are_one_symbol(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.cs": _PARTIAL})
    classes = _named(result, "P", "class")
    methods = _named(result, "P.M", "method")
    assert len(classes) == 1, [c.span for c in classes]
    assert len(methods) == 1, [m.span for m in methods]
    # The first half is kept: its span, and both halves' bases.
    assert classes[0].span.start_line == 4
    assert methods[0].span.start_line == 5
    assert classes[0].meta["base_classes"] == ["IA", "IB"]
    # Control: the halves' other members are untouched.
    assert len(_named(result, "P.Keep")) == 1 and len(_named(result, "P.Helper")) == 1


def test_a_merged_half_keeps_the_id_the_first_half_had(tmp_path: Path) -> None:
    merged_dir = tmp_path / "merged"
    merged_dir.mkdir()
    merged = _analyze(merged_dir, {"a.cs": _PARTIAL})
    alone_dir = tmp_path / "alone"
    alone_dir.mkdir()
    alone = _analyze(alone_dir, {"a.cs": _PARTIAL.split("  partial class P : IB")[0] + "}\n"})
    for name, kind in (("P", "class"), ("P.M", "method")):
        assert _named(merged, name, kind)[0].stable_id == _named(alone, name, kind)[0].stable_id


def test_a_call_in_the_other_half_is_credited_to_the_kept_symbol(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.cs": _PARTIAL})
    by_id = {s.id: s for s in result.symbols}
    calls = [e for e in result.edges if e.edge_type == "calls" and e.line == 9]
    assert calls, "the call in the implementing half is emitted"
    assert {(by_id[e.src].name, by_id[e.src].span.start_line) for e in calls} == {("P.M", 5)}


def test_partial_halves_in_two_files_stay_two_and_overloads_stay_apart(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "a.cs": "partial class P { partial void M(int x); void F(int a) {} void F(string a) {} }\n",
        "b.cs": "partial class P { partial void M(int x) { } }\n",
    })
    assert len(_named(result, "P", "class")) == 2
    assert len(_named(result, "P.M", "method")) == 2
    overloads = _named(result, "P.F", "method")
    assert len(overloads) == 2 and len({o.stable_id for o in overloads}) == 2


def test_partial_types_of_two_arities_in_one_file_stay_two(tmp_path: Path) -> None:
    """``partial class Policy`` and ``partial class Policy<TResult>`` share a
    name and a stable id and are two types (Polly's ``Policy.HandleSyntax.cs``):
    each keeps its symbol and its members, which a pass files by position."""
    result = _analyze(tmp_path, {"a.cs": (
        "partial class Policy { static void Handle<T>() { } }\n"
        "partial class Policy<TResult> { static void Handle<T>() { } }\n"
        "partial class Policy { }\n"
    )})
    classes = sorted((c.span.start_line, c.meta["type_arity"])
                     for c in _named(result, "Policy", "class"))
    # Control: the third declaration is a half of the first, and merged.
    assert classes == [(1, 0), (2, 1)]
    assert sorted(m.span.start_line for m in _named(result, "Policy.Handle", "method")) == [1, 2]


def test_a_non_partial_twin_is_not_merged(tmp_path: Path) -> None:
    """Two same-named classes without ``partial`` (a compile error, or two
    ``#if`` alternatives) are not one declaration: both are kept."""
    result = _analyze(tmp_path, {"a.cs": "class Q { }\nclass Q { }\n"})
    assert len(_named(result, "Q", "class")) == 2


# ---------------------------------------------------------- local functions

_LOCALS = """class C {
  void Outer() {
    int Local(int y) { Helper(); return y; }
    Local(1);
  }
  void Helper() { }
  void F(int a) { void H() { } }
  void F(string a) { void H() { } }
  int P {
    get { void H() { } return 0; }
    set { void H() { } }
  }
}
"""


def test_a_local_function_is_a_symbol_called_by_its_member(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.cs": _LOCALS})
    local = _named(result, "C.Outer.Local", "function")
    assert len(local) == 1, sorted(s.name for s in result.symbols)
    assert local[0].qualified_name == "C.Outer.Local"
    assert local[0].signature == "(int y) int"
    by_id = {s.id: s for s in result.symbols}
    call = next(e for e in result.edges if e.edge_type == "calls" and e.line == 4)
    assert (by_id[call.src].name, call.dst) == ("C.Outer", local[0].id)
    assert call.resolved_by == resolved_by.LEXICAL_SCOPE
    # The call in its body is the local function's, not the method's.
    inner = next(e for e in result.edges if e.edge_type == "calls" and e.line == 3)
    assert inner.src == local[0].id


def test_locals_of_two_overloads_and_two_accessors_do_not_tie(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.cs": _LOCALS})
    in_f = _named(result, "C.F.H", "function")
    in_p = _named(result, "C.P.H", "function")
    assert len(in_f) == 2 and len(in_p) == 2
    assert len({s.stable_id for s in in_f + in_p}) == 4


def test_a_member_keeps_its_id_when_a_local_function_is_added(tmp_path: Path) -> None:
    """Control: the member around a local function hashes what it did."""
    with_local = _analyze(tmp_path, {"a.cs": _LOCALS})
    bare_dir = tmp_path / "bare"
    bare_dir.mkdir()
    bare = _analyze(bare_dir, {"a.cs": "class C {\n  void Outer() { }\n}\n"})
    assert _named(with_local, "C.Outer")[0].stable_id == _named(bare, "C.Outer")[0].stable_id


# -------------------------------------------------------- delegates, records

def test_a_delegate_is_a_type_symbol(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.cs": (
        "namespace N {\n"
        "  delegate void D(int x);\n"
        "  delegate void D<T>(T x);\n"
        "  class C { public delegate int Inner(string s); }\n"
        "}\n"
    )})
    top = _named(result, "D", "type")
    assert len(top) == 2 and len({d.stable_id for d in top}) == 2
    assert {d.meta["type_arity"] for d in top} == {0, 1}
    inner = _named(result, "Inner", "type")
    assert len(inner) == 1 and inner[0].qualified_name == "N.C.Inner"
    assert inner[0].signature == "(string s) int" and inner[0].is_exported


def test_positional_record_parameters_are_properties(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.cs": (
        "record R(int A, string B);\n"
        "record struct S(int X);\n"
        "record E(int A) { public int A { get; init; } = A; }\n"
        "class PC(int z) { }\n"
    )})
    props = sorted(s.name for s in result.symbols if s.kind == "property")
    # E.A is the explicit property only; a class's primary-constructor
    # parameter is no member.
    assert props == ["E.A", "R.A", "R.B", "S.X"], props
    assert not _named(result, "PC.z")


def test_a_record_parameter_hashes_as_the_property_it_declares(tmp_path: Path) -> None:
    positional = _analyze(tmp_path, {"a.cs": "record R(int A);\n"})
    explicit_dir = tmp_path / "explicit"
    explicit_dir.mkdir()
    explicit = _analyze(explicit_dir, {"a.cs": "record R { public int A { get; init; } }\n"})
    assert _named(positional, "R.A")[0].stable_id == _named(explicit, "R.A")[0].stable_id


def test_a_field_like_event_is_an_event_symbol(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.cs": (
        "class C {\n"
        "  public event System.EventHandler E3, E4;\n"
        "  event System.EventHandler E5 { add {} remove {} }\n"
        "}\n"
    )})
    events = sorted((s.name, s.signature) for s in result.symbols if s.kind == "event")
    assert events == [
        ("C.E3", "System.EventHandler"), ("C.E4", "System.EventHandler"),
        ("C.E5", "System.EventHandler"),
    ]


def test_merged_halves_join_their_alias_bases(tmp_path: Path) -> None:
    """A base written as a ``using`` alias in each half: both halves' alias
    maps are kept on the merged class."""
    result = _analyze(tmp_path, {"a.cs": (
        "using B = X.Base;\nusing C = X.Other;\n"
        "partial class P : B { }\npartial class P : C { }\n"
    )})
    (cls,) = _named(result, "P", "class")
    assert cls.meta["base_class_imports"] == {"B": "X.Base", "C": "X.Other"}


def test_a_local_function_in_an_operator_and_an_indexer_is_labelled_by_it(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.cs": (
        "class C {\n"
        "  public static C operator +(C a, C b) { void H() { } return a; }\n"
        "  public static C operator -(C a, C b) { void H() { } return a; }\n"
        "  int this[int i] { get { void H() { } return 0; } }\n"
        "}\n"
    )})
    names = sorted(s.name for s in result.symbols if s.kind == "function")
    assert names == ["C.operator+.H", "C.operator-.H", "C.this[].H"]
    assert len({s.stable_id for s in result.symbols if s.kind == "function"}) == 3


def test_an_attributed_delegate_records_its_attribute(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.cs": "[Marker] delegate void D();\n"})
    (d,) = _named(result, "D", "type")
    assert [a["name"] for a in d.meta["annotations"]] == ["Marker"]


def test_a_record_field_of_a_parameters_name_is_the_member(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.cs": "record R(int A, int B) { public readonly int A = A; }\n"})
    assert sorted(s.name for s in result.symbols if s.kind == "property") == ["R.B"]
    assert len(_named(result, "R.A", "field")) == 1
