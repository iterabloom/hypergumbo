# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/asm.py
"""A label the file exports is an exported symbol.

NASM ``global name`` (a comma list, ``name:function hidden``), GAS ``.globl`` /
``.global`` and x86inc's ``cglobal`` (whose expansion is ``global name`` then
``name:``) make a label linkable from other object files: C calls it. The
analyzer read none of them, so an exported label nothing in the tree calls
was a dead-code candidate. It is now ``is_exported``, which is what the
dead-code view's export seeds read. ``extern`` exports nothing, and a
directive naming a label another file defines marks nothing. The stable id
does not read it. (history: WI-nuhor-kozas)
"""
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from hypergumbo_core.cli import build_parser, cmd_dead_code_maybe, run_behavior_map
from hypergumbo_lang_extended1.asm import analyze_asm

NASM = """\
SECTION .text
global lonely
global hid:function hidden, also
GLOBAL shout
extern ext1
alone:
    ret
lonely:
    ret
hid:
    ret
also:
    ret
shout:
    ret
ext1:
    ret
"""

GAS = """\
.text
.globl gfoo
.global gbar
gfoo:
    ret
gbar:
    ret
glocal:
    ret
"""

X86INC = """\
SECTION .text
INIT_XMM sse2
cglobal cfoo, 2
.loop1:
    RET
"""

OTHER = """\
SECTION .text
global defined_elsewhere
here:
    call there
    ret
there:
    ret
"""


def _write(repo: Path) -> None:
    for name, text in (("n.asm", NASM), ("g.s", GAS), ("c.asm", X86INC), ("o.asm", OTHER)):
        (repo / name).write_text(text)
    (repo / "d.asm").write_text("SECTION .text\ndefined_elsewhere:\n    ret\n")


def _exported(repo: Path) -> dict[str, object]:
    return {f"{s.path}:{s.name}": s.is_exported for s in analyze_asm(repo).symbols}


def test_exporting_directives_mark_their_labels(tmp_path: Path) -> None:
    _write(tmp_path)
    got = _exported(tmp_path)
    assert got["n.asm:lonely"] is True
    assert got["n.asm:hid"] is True and got["n.asm:also"] is True
    assert got["n.asm:shout"] is True  # NASM directives are case-insensitive
    assert got["g.s:gfoo"] is True and got["g.s:gbar"] is True
    assert got["c.asm:cfoo_sse2"] is True
    # Controls: no directive, ``extern``, a local label, another file's label.
    assert got["n.asm:alone"] is None
    assert got["n.asm:ext1"] is None
    assert got["g.s:glocal"] is None
    assert got["c.asm:.loop1"] is None
    assert got["o.asm:here"] is None
    assert got["d.asm:defined_elsewhere"] is None


def test_the_mark_moves_no_stable_id(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "n.asm").write_text(NASM)
    (tmp_path / "b" / "n.asm").write_text(NASM.replace("global lonely\n", ""))
    a = {s.name: s for s in analyze_asm(tmp_path / "a").symbols}
    b = {s.name: s for s in analyze_asm(tmp_path / "b").symbols}
    assert a["lonely"].is_exported is True and b["lonely"].is_exported is None
    assert a["lonely"].stable_id == b["lonely"].stable_id


def test_an_exported_uncalled_label_is_no_dead_code_candidate(tmp_path: Path) -> None:
    _write(tmp_path)
    map_file = tmp_path / "map.json"
    run_behavior_map(repo_root=tmp_path, out_path=map_file, include_sketch_precomputed=False)
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(io.StringIO()):
        assert cmd_dead_code_maybe(build_parser().parse_args([
            "dead-code-maybe", str(tmp_path), "--input", str(map_file), "--format", "json",
        ])) == 0
    dead = {f'{c["path"]}:{c["name"]}' for c in json.loads(out.getvalue())["dead_candidates"]}
    for exported in ("n.asm:lonely", "n.asm:hid", "g.s:gfoo", "c.asm:cfoo_sse2"):
        assert exported not in dead, dead
    # Controls: an unexported label nothing calls stays a candidate (the one
    # call, ``here`` -> ``there``, is the call evidence the view needs to
    # report asm functions at all).
    assert {"n.asm:alone", "g.s:glocal"} <= dead, dead
