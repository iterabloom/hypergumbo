# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/asm.py
"""x86inc's ``cglobal`` line opens a function (NASM).

``cglobal foo, 3, 3`` is a macro of x86inc.asm that declares and opens the
function ``foo``; the analyzer read it as an instruction, so ``foo`` had no
symbol, a local label after it (``.main_part2``) was owned by whatever plain
label came before, two functions' ``.main_part2`` tied, a ``call
.main_part2`` was bound by neither, and the caller of a call was the nearest
LOCAL label. Now the line is a function symbol, it owns the local labels
after it, a local label's call binds the one of the function it is written
in, and the caller is that function. Only ``cglobal``: other macro packages'
lines are not read. (history: WI-nuhor-kozas, decision C6, stable-id scheme
v21)
"""
from pathlib import Path

from hypergumbo_lang_extended1.asm import analyze_asm

SOURCE = """\
%include "x86inc.asm"
SECTION .text
cglobal foo, 3, 3
.main_part2:
    call .main_part2
    ret
cglobal bar, 3, 3
.main_part2:
    call .main_part2
    call foo.main_part2
    ret
plain:
.loop1:
    call .loop1
    ret
"""


def _result(tmp_path: Path):
    (tmp_path / "a.asm").write_text(SOURCE)
    return analyze_asm(tmp_path)


def test_a_cglobal_line_is_a_function(tmp_path: Path) -> None:
    syms = _result(tmp_path).symbols
    got = sorted((s.name, s.span.start_line, s.kind) for s in syms)
    assert got == [
        (".loop1", 13, "function"), (".main_part2", 4, "function"),
        (".main_part2", 8, "function"), ("bar", 7, "function"),
        ("foo", 3, "function"), ("plain", 12, "function"),
    ]


def test_the_two_local_labels_have_two_stable_ids(tmp_path: Path) -> None:
    labels = [s for s in _result(tmp_path).symbols if s.name == ".main_part2"]
    assert len({s.stable_id for s in labels}) == 2


def test_a_local_call_binds_its_own_functions_label(tmp_path: Path) -> None:
    result = _result(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    calls = sorted(
        (by_id[e.src].name, by_id[e.dst].name, by_id[e.dst].span.start_line)
        for e in result.edges
        if e.edge_type == "calls" and e.src in by_id and e.dst in by_id
    )
    assert calls == [
        ("bar", ".main_part2", 4),  # ``foo.main_part2``: the full name
        ("bar", ".main_part2", 8),
        ("foo", ".main_part2", 4),
        # Control: a plain label owns its local label as before; the caller
        # is the plain label.
        ("plain", ".loop1", 13),
    ]


def test_another_macro_opens_nothing(tmp_path: Path) -> None:
    (tmp_path / "b.asm").write_text(
        "SECTION .text\ncvisible zzz, 1\n.x1:\n    ret\nCGLOBAL yyy\n"
    )
    names = {s.name for s in analyze_asm(tmp_path).symbols}
    assert names == {".x1"}


def test_the_cpu_suffix_names_each_build(tmp_path: Path) -> None:
    """x86inc appends the suffix the last ``INIT_*`` line set: one file
    builds ``foo`` per cpu, and the builds are two functions with two names
    (and their local labels two owners)."""
    (tmp_path / "c.asm").write_text(
        "SECTION .text\nINIT_XMM sse2\ncglobal foo, 2\n.loop1:\n    call .loop1\n    RET\n"
        "INIT_YMM avx2, fma3\ncglobal foo, 2\n.loop1:\n    call .loop1\n    RET\n"
        "INIT_XMM\ncglobal bar, 1\n    RET\n"
    )
    result = analyze_asm(tmp_path)
    names = sorted((s.name, s.span.start_line) for s in result.symbols)
    assert names == [
        (".loop1", 4), (".loop1", 9), ("bar", 13),
        ("foo_avx2_fma3", 8), ("foo_sse2", 3),
    ]
    loops = [s for s in result.symbols if s.name == ".loop1"]
    assert len({s.stable_id for s in loops}) == 2
