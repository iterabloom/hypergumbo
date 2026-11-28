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
            (e.meta or {}).get("resolved_by"),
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
