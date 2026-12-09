# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/c.py
"""A macro call that tree-sitter-c reads as a prototype mints no function
(WI-virir form 3, WI-tikop's rule).

zstd's ``lib/compress/zstd_opt.c`` invokes a code-generating macro three times
(``GEN_ZSTD_BT_GET_ALL_MATCHES(noDict)`` ...), then defines a macro whose body
lists ``ZSTD_BT_GET_ALL_MATCHES_FN(dictMode, 3)``, ... . With nothing expanded,
parse recovery folds it all into ONE ``declaration`` whose declarators are the
macro calls, each with a "parameter list" ``(dictMode, 3)`` that holds an
``ERROR``: ``3`` is no parameter. Each was minted as a ``function`` named
``ZSTD_BT_GET_ALL_MATCHES_FN`` with the declaration's span, so three nodes
held one node id. A prototype whose parameter list does not parse names no
function: it mints no symbol. A prototype that parses is minted as before.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.c import analyze_c

_ZSTD = (
    "#define GEN(dictMode)  \\\n"
    "    GEN_(dictMode, 3)\n"
    "\n"
    "GEN(noDict)\n"
    "GEN(extDict)\n"
    "GEN(dictMatchState)\n"
    "\n"
    "#define ARRAY(dictMode)  \\\n"
    "    {                    \\\n"
    "        FN(dictMode, 3), \\\n"
    "        FN(dictMode, 4), \\\n"
    "        FN(dictMode, 5), \\\n"
    "        FN(dictMode, 6)  \\\n"
    "    }\n"
    "\n"
    "static fn_t\n"
    "select_fn(int const dictMode)\n"
    "{\n"
    "    fn_t const fns[3][4] = {\n"
    "        ARRAY(noDict),\n"
    "        ARRAY(extDict)\n"
    "    };\n"
    "    return fns[dictMode][0];\n"
    "}\n"
)


def _functions(root: Path, text: str) -> list[Symbol]:
    root.mkdir(parents=True, exist_ok=True)
    (root / "opt.c").write_text(text)
    return [s for s in analyze_c(root).symbols if s.kind == "function"]


def test_macro_calls_read_as_prototypes_mint_no_function(tmp_path: Path) -> None:
    funcs = _functions(tmp_path, _ZSTD)
    assert not [s for s in funcs if s.name == "FN"]
    ids = [s.id for s in funcs]
    assert len(ids) == len(set(ids))


def test_prototypes_that_parse_are_kept(tmp_path: Path) -> None:
    funcs = _functions(tmp_path, (
        "int f(int a, int b);\n"
        "int g(void), h(char *s);\n"
        "int v(const char *fmt, ...);\n"
        "void k(int n, int a[n]);\n"
    ))
    assert sorted(s.name for s in funcs) == ["f", "g", "h", "k", "v"]
    assert all("declaration" in s.modifiers for s in funcs)
