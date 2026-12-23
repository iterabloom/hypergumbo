# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/c.py
"""A C function definition records ``meta["c_linkage"]`` when it has external
C linkage: every function of a C translation unit does, except a ``static`` one
(internal linkage) and one whose specifiers hold a macro that may expand to
``static``. A prototype is no definition and records nothing. The fact is the
name a foreign ``extern "C"`` declaration (a Rust extern block) links to.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.c import analyze_c

SOURCE = """\
int api(int a) { return a; }
static int hidden(int a) { return a; }
int proto_only(int a);
#define STATIC_IF static
STATIC_IF int macro_spec(int a) { return a; }
"""


def test_non_static_definition_has_c_linkage(tmp_path: Path) -> None:
    (tmp_path / "side.c").write_text(SOURCE)
    found = {s.name: s for s in analyze_c(tmp_path).symbols if s.kind == "function"}
    assert set(found) >= {"api", "hidden", "proto_only", "macro_spec"}, sorted(found)
    assert (found["api"].meta or {}).get("c_linkage") is True
    for name in ("hidden", "proto_only", "macro_spec"):
        assert "c_linkage" not in (found[name].meta or {}), name
