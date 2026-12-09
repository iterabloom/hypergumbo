# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/erlang.py
"""A comment in a parameter list is not a parameter.

The grammar makes a comment between two parameters a child of ``expr_args``,
and the declaration's counter counted it: ``f(A, % first\\n B)`` was ``f/3``,
and a real ``f/3`` written after it was coalesced into the same symbol (same
name and arity). The call side already left comments out (``_call_arity``);
both now read one counter. (history: WI-dirus part 7, stable-id scheme v21)
"""
from pathlib import Path

from hypergumbo_lang_common.erlang import analyze_erlang


def _functions(tmp_path: Path, source: str) -> dict:
    (tmp_path / "m.erl").write_text(source)
    return {
        s.name: s for s in analyze_erlang(tmp_path).symbols if s.kind == "function"
    }


def test_a_comment_does_not_raise_the_arity(tmp_path: Path) -> None:
    fns = _functions(tmp_path, (
        "-module(m).\n-export([f/2, g/2]).\n"
        "f(A, % first\n  B) -> A + B.\n"
        "g(A, B) -> A + B.\n"
    ))
    assert set(fns) == {"f/2", "g/2"}
    assert fns["f/2"].meta["arity"] == 2
    assert fns["f/2"].signature == "(A, B)"


def test_the_commented_function_and_a_real_three_ary_stay_two(tmp_path: Path) -> None:
    fns = _functions(tmp_path, (
        "-module(m).\n-export([f/2, f/3]).\n"
        "f(A, % first\n  B) -> A + B.\n"
        "f(A, B, C) -> A + B + C.\n"
    ))
    assert set(fns) == {"f/2", "f/3"}
    assert (fns["f/2"].span.start_line, fns["f/2"].span.end_line) == (3, 4)
    assert (fns["f/3"].span.start_line, fns["f/3"].span.end_line) == (5, 5)


def test_a_commented_declaration_has_the_id_of_the_plain_one(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    commented = _functions(tmp_path / "a", "-module(m).\nf(A, % why\n  B) -> A + B.\n")
    plain = _functions(tmp_path / "b", "-module(m).\nf(A,\n  B) -> A + B.\n")
    assert commented["f/2"].stable_id == plain["f/2"].stable_id


def test_a_call_inside_the_commented_function_starts_on_it(tmp_path: Path) -> None:
    (tmp_path / "m.erl").write_text(
        "-module(m).\nf(A, % first\n  B) -> g(A, B).\ng(A, B) -> A + B.\n"
    )
    result = analyze_erlang(tmp_path)
    by_id = {s.id: s.name for s in result.symbols}
    calls = [
        (by_id[e.src], by_id.get(e.dst)) for e in result.edges
        if e.edge_type == "calls" and e.src in by_id
    ]
    assert ("f/2", "g/2") in calls


def test_a_commented_callback_counts_its_parameters(tmp_path: Path) -> None:
    (tmp_path / "b.erl").write_text(
        "-module(b).\n-callback handle(Req :: term(), % the request\n"
        "                 State :: term()) -> ok.\n"
    )
    names = {s.name for s in analyze_erlang(tmp_path).symbols if s.kind == "function"}
    assert "handle/2" in names
