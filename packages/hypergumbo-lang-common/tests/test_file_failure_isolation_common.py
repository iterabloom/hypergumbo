# SPDX-License-Identifier: AGPL-3.0-or-later
"""In every analyzer of this package with its own loop over files, one file
that raises costs that file, not the pass.

Each loop reads one file inside ``analyze.base.skipping_failed_file``: an
exception (a ``RecursionError`` on a nesting too deep, a bug one construct
reaches) is recorded in ``limits.failed_files`` with an ``analysis_error``
reason naming the step, and the other files are read. Here one step of each
analyzer is made to raise for the file ``bad`` only (a path whose stem or
directory is ``bad``), and the ``ok`` file must still be analysed.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import pytest

from hypergumbo_lang_common import (
    handlebars, just, latex, matlab, meson, proto, purescript, qml, racket, robot, rst,
    scheme, scss, starlark, svelte, thrift, vue,
)


def _names_bad(value: object) -> bool:
    if isinstance(value, (str, Path)) and len(str(value)) < 300:
        path = Path(str(value))
        return path.stem == "bad" or "bad" in path.parts
    rel_path = getattr(value, "rel_path", None)
    return isinstance(rel_path, str) and _names_bad(rel_path)


def _raising_for_bad(real: Callable[..., Any]) -> Callable[..., Any]:
    def patched(*args: Any, **kwargs: Any) -> Any:
        if any(_names_bad(a) for a in (*args, *kwargs.values())):
            raise RecursionError("maximum recursion depth exceeded")
        return real(*args, **kwargs)
    return patched


def _pair(name: str, bad: str, ok: str) -> dict[str, str]:
    return {name.replace("{}", "bad"): bad, name.replace("{}", "ok"): ok}


LATEX = _pair("{}.tex", "\\section{B}\\label{b}\\ref{o}\n", "\\section{O}\\label{o}\\ref{b}\n")
PROTO = _pair("{}.proto", 'syntax = "proto3";\nmessage B {}\n', 'syntax = "proto3";\nmessage O {}\n')
THRIFT = _pair("{}.thrift", "struct B {}\n", "struct O {}\n")
STARLARK = _pair("{}/BUILD", 'def b():\n    o()\ncc_library(name = "b")\n',
                 'def o():\n    b()\ncc_library(name = "o")\n')
QML = _pair("{}.qml", "Item {\n    function b() { o() }\n}\n", "Item {\n    function o() { b() }\n}\n")
PURS = _pair("{}.purs", "module B where\nb x = o x\n", "module O where\no x = b x\n")
RST = _pair("{}.rst", "Bad\n===\n\nSee :ref:`o`.\n", "Ok\n==\n\nSee :ref:`b`.\n")
SVELTE = _pair("{}.svelte", '<div class="b">\n  <slot />\n</div>\n',
               '<div class="o">\n  <slot />\n</div>\n')
VUE = _pair("{}.vue", '<template>\n  <div v-if="b">B</div>\n</template>\n',
            '<template>\n  <div v-if="o">O</div>\n</template>\n')
MATLAB = _pair("{}.m", "function b()\n  o();\nend\n", "function o()\n  b();\nend\n")
MESON = _pair("{}/meson.build", "b = executable('b', 'b.c')\n", "o = executable('o', 'o.c')\n")
RACKET = _pair("{}.rkt", "#lang racket\n(define (b) (o))\n", "#lang racket\n(define (o) (b))\n")
ROBOT = _pair("{}.robot", "*** Keywords ***\nB\n    O\n", "*** Keywords ***\nO\n    B\n")
SCHEME = _pair("{}.scm", "(define (b) (o))\n", "(define (o) (b))\n")
SCSS = _pair("{}.scss", "@mixin b { color: red; }\n", "@mixin o { color: red; }\n")
HBS = _pair("{}.hbs", "{{> o}}\n{{#if x}}b{{/if}}\n", "{{> b}}\n{{#if x}}o{{/if}}\n")
JUST = _pair("{}/justfile", "b:\n    echo b\n", "o:\n    echo o\n")

CASES = [
    # (analyze, files, owner, attribute, step, the failed file's symbols kept)
    (latex.analyze_latex, LATEX, latex, "_extract_symbols_from_file", "symbols", False),
    (latex.analyze_latex, LATEX, latex, "_extract_edges_from_file", "edges", True),
    (proto.analyze_proto, PROTO, proto, "_extract_symbols_and_edges", "symbols", False),
    (thrift.analyze_thrift, THRIFT, thrift, "_extract_symbols_and_edges", "symbols", False),
    (starlark.analyze_starlark, STARLARK, starlark, "_extract_starlark_symbols", "symbols", False),
    (starlark.analyze_starlark, STARLARK, starlark, "_extract_starlark_edges", "edges", True),
    (qml.analyze_qml, QML, qml, "_tree_types", "symbols", False),
    (purescript.analyze_purescript, PURS, purescript._PureScriptExtractor, "_extract_symbols",
     "symbols", False),
    (purescript.analyze_purescript, PURS, purescript._PureScriptExtractor, "_extract_edges",
     "edges", True),
    (rst.analyze_rst, RST, rst._RSTExtractor, "_extract_symbols", "symbols", False),
    (svelte.analyze_svelte, SVELTE, svelte, "_extract_svelte_symbols", "symbols", False),
    (vue.analyze_vue, VUE, vue.VueAnalyzer, "_extract_symbols", "symbols", False),
    (matlab.analyze_matlab, MATLAB, matlab, "_extract_symbols_recursive", "symbols", False),
    (matlab.analyze_matlab, MATLAB, matlab, "_extract_edges_recursive", "edges", True),
    (meson.analyze_meson, MESON, meson, "_extract_symbols_recursive", "symbols", False),
    (meson.analyze_meson, MESON, meson, "_extract_edges_recursive", "edges", True),
    (racket.analyze_racket, RACKET, racket._RacketExtractor, "_extract_symbols", "symbols", False),
    (racket.analyze_racket, RACKET, racket._RacketExtractor, "_extract_edges", "edges", True),
    (robot.analyze_robot, ROBOT, robot._RobotExtractor, "extract_symbols", "symbols", False),
    (robot.analyze_robot, ROBOT, robot._RobotExtractor, "extract_edges", "edges", True),
    (scheme.analyze_scheme, SCHEME, scheme, "_extract_scheme_symbols", "symbols", False),
    (scheme.analyze_scheme, SCHEME, scheme, "_extract_scheme_edges", "edges", True),
    (scss.analyze_scss, SCSS, scss, "_extract_scss_symbols", "symbols", False),
    (handlebars.analyze_handlebars, HBS, handlebars, "_make_symbol_id", "symbols", False),
    (just.analyze_just, JUST, just, "_make_symbol_id", "symbols", False),
]


@pytest.mark.parametrize(
    ("analyze", "files", "owner", "attribute", "step", "kept"), CASES,
    ids=[f"{getattr(c[2], '__name__', c[2])}.{c[3]}" for c in CASES],
)
def test_one_file_that_raises_is_skipped_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    analyze: Callable[[Path], Any], files: dict[str, str], owner: Any, attribute: str,
    step: str, kept: bool,
) -> None:
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(owner, attribute, _raising_for_bad(getattr(owner, attribute)))
    result = analyze(tmp_path)
    assert not result.skipped, result.skip_reason
    stems = {_file_key(s.path) for s in result.symbols}
    assert "ok" in stems, [(s.name, s.path) for s in result.symbols]
    assert ("bad" in stems) is kept
    reasons = {_file_key(f["path"]): f["reason"] for f in result.run.failed_files
               if f["reason"].startswith("analysis_error")}
    assert reasons["bad"].startswith(f"analysis_error: {step}: RecursionError: ")
    assert "ok" not in reasons


def _file_key(path: str) -> str:
    """``bad`` / ``ok``: the file's stem, or its directory for a file whose
    name is fixed (``bad/BUILD``)."""
    p = Path(path)
    return p.stem if p.stem in ("bad", "ok") else p.parent.name
