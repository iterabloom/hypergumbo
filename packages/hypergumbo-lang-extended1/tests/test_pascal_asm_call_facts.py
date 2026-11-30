# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/pascal.py
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/asm.py
"""A routine or a label several files declare is the caller's own file's, or
nobody's (ADR-0064, batch 5f).

Both analyzers looked a bare call up in a registry of the whole run keyed by
name, the last file read winning. Example programs that each declare their
own helper of one name (sherpa-onnx's Pascal examples: all 10 of its resolved
Pascal calls were of this kind) and assembly files that each define a local
label of one name (ffmpeg's x86 tree: 13 of 31) were bound to one another.
The caller's own file's declaration is bound (``core.own_file_first``); a
name several files declare and the caller's does not is unresolved; a name
one other file declares keeps its bind and its mark ``name`` (nothing scopes
it: no ``uses`` clause and no ``global`` / ``extern`` directive is read).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_extended1.asm import analyze_asm
from hypergumbo_lang_extended1.pascal import analyze_pascal

_PROGRAM = "program {name};\nprocedure Helper; begin end;\nprocedure Run;\nbegin\n  Helper;\nend;\nbegin\nend.\n"
_USER = "program user;\nprocedure Go;\nbegin\n  Helper;\nend;\nbegin\nend.\n"


def _calls(result) -> dict[str, tuple[str, str | None]]:
    """``{caller file: (target file or "unresolved", mark)}`` for the one
    call each file makes."""
    by_id = {s.id: s for s in result.symbols}
    out: dict[str, tuple[str, str | None]] = {}
    for e in result.edges:
        if e.edge_type != "calls":
            continue
        target = by_id.get(e.dst)
        out[by_id[e.src].path] = (
            target.path if target is not None and e.is_resolved else "unresolved",
            e.resolved_by,
        )
    return out


@pytest.mark.parametrize("first, second", [("a.pas", "z.pas"), ("z.pas", "a.pas")])
def test_a_pascal_routine_two_programs_declare(tmp_path: Path, first: str, second: str) -> None:
    (tmp_path / first).write_text(_PROGRAM.format(name="one"))
    (tmp_path / second).write_text(_PROGRAM.format(name="two"))
    (tmp_path / "m.pas").write_text(_USER)
    calls = _calls(analyze_pascal(tmp_path))
    assert calls[first] == (first, "same_module")
    assert calls[second] == (second, "same_module")
    assert calls["m.pas"] == ("unresolved", None)


def test_a_pascal_routine_one_other_file_declares_keeps_its_name_bind(tmp_path: Path) -> None:
    (tmp_path / "lib.pas").write_text(_PROGRAM.format(name="lib"))
    (tmp_path / "m.pas").write_text(_USER)
    assert _calls(analyze_pascal(tmp_path))["m.pas"] == ("lib.pas", "name")


_ASM = ".globl {entry}\n{entry}:\n    call helper\n    ret\n\nhelper:\n    ret\n"
_ASM_USER = ".globl go\ngo:\n    call helper\n    ret\n"


@pytest.mark.parametrize("first, second", [("a.s", "z.s"), ("z.s", "a.s")])
def test_an_asm_label_two_files_define(tmp_path: Path, first: str, second: str) -> None:
    (tmp_path / first).write_text(_ASM.format(entry="one"))
    (tmp_path / second).write_text(_ASM.format(entry="two"))
    (tmp_path / "m.s").write_text(_ASM_USER)
    calls = _calls(analyze_asm(tmp_path))
    assert calls[first] == (first, "same_file")
    assert calls[second] == (second, "same_file")
    assert calls["m.s"] == ("unresolved", None)


def test_an_asm_label_one_other_file_defines_keeps_its_name_bind(tmp_path: Path) -> None:
    (tmp_path / "lib.s").write_text(_ASM.format(entry="one"))
    (tmp_path / "m.s").write_text(_ASM_USER)
    assert _calls(analyze_asm(tmp_path))["m.s"] == ("lib.s", "name")


def test_an_asm_local_label_a_file_defines_twice_is_its_functions(tmp_path: Path) -> None:
    """A label written with a leading dot is local to the function above it
    (NASM), and one file defines ``.main1`` under several functions. A ``call
    .main1`` means the ``.main1`` of the function it is written in
    (WI-nuhor-kozas). It was bound to the LAST ``.main1`` of the file (a blind
    judge found 4 of 15 new assembly edges on ffmpeg wrong this way), and
    then to none, while the owner was not modelled.
    (The names carry a digit on purpose: the grammar reads a dotted name of
    letters only as a directive word, and the analyzer makes no symbol of
    such a label at all, which is filed.)"""
    (tmp_path / "a.asm").write_text(
        "first:\n    call .main1\n    ret\n.main1:\n    ret\n"
        "second:\n    call .main1\n    ret\n.main1:\n    ret\n"
    )
    result = analyze_asm(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    calls = sorted(
        (by_id[e.src].name, by_id[e.dst].span.start_line)
        for e in result.edges if e.edge_type == "calls"
    )
    assert calls == [("first", 4), ("second", 9)]


def test_an_asm_local_label_defined_once_in_the_file_is_bound(tmp_path: Path) -> None:
    """Control of the test above."""
    (tmp_path / "a.asm").write_text("first:\n    call .main1\n    ret\n.main1:\n    ret\n")
    (call,) = [e for e in analyze_asm(tmp_path).edges if e.edge_type == "calls"]
    assert call.is_resolved and call.resolved_by == "same_file"


def test_an_asm_local_label_of_another_file_is_never_the_callee(tmp_path: Path) -> None:
    """``call .helper2`` where only ANOTHER file defines ``.helper2``: a
    dot-local label is not visible outside its file (NASM's local labels,
    GAS's ``.L`` labels), so the call is unresolved. (2 of 15 judged.)"""
    (tmp_path / "lib.asm").write_text("entry:\n    ret\n.helper2:\n    ret\n")
    (tmp_path / "m.asm").write_text("go:\n    call .helper2\n    ret\n")
    (call,) = [e for e in analyze_asm(tmp_path).edges if e.edge_type == "calls"]
    assert not call.is_resolved
