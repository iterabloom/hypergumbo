# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/tcl.py
"""A Tcl call is bound on Tcl's own rule, or reported (ADR-0064).

Tcl reads a command name in the namespace of the proc that runs it and then
in the global one, and the analyzer follows that order. Three cases must not
share one mark: a proc the global namespace declares once is Tcl's own rule
and is bound; a proc that SEVERAL files declare is the caller's own file's
or nobody's (test files that each define their own helper are never loaded
together, so "whichever file was read last" is a pick); and a bare word is
never bound to a proc of a namespace it does not name (``other`` is not
``util::other``: that would be a guess).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_extended1.tcl import analyze_tcl


def _calls(root: Path) -> dict[tuple[str, str], tuple[str, str | None]]:
    """``{(caller file, callee word): (target file or "unresolved", mark)}``."""
    result = analyze_tcl(root)
    by_id = {s.id: s for s in result.symbols}
    out: dict[tuple[str, str], tuple[str, str | None]] = {}
    for e in result.edges:
        if e.edge_type != "calls":
            continue
        caller = by_id[e.src]
        target = by_id.get(e.dst)
        word = target.name if target is not None else e.dst.split(":")[-2]
        out[(caller.path, word)] = (
            target.path if target is not None and e.is_resolved else "unresolved",
            e.resolved_by,
        )
    return out


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


@pytest.mark.parametrize("first, second", [("a_suite.tcl", "z_suite.tcl"), ("z_suite.tcl", "a_suite.tcl")])
def test_a_proc_several_files_declare_is_the_callers_own_files_or_nobodys(
    tmp_path: Path, first: str, second: str,
) -> None:
    """Two test files each define ``setup`` and are never loaded together. A
    call in one of them runs its own; a call in a third file cannot tell,
    whichever file the run reads last."""
    _write(tmp_path, {
        first: "proc setup {} {\n    return 1\n}\nproc go {} {\n    setup\n}\n",
        second: "proc setup {} {\n    return 2\n}\nproc go2 {} {\n    setup\n}\n",
        "m_runner.tcl": "proc run {} {\n    setup\n}\n",
    })
    calls = _calls(tmp_path)
    assert calls[(first, "setup")] == (first, "same_module")
    assert calls[(second, "setup")] == (second, "same_module")
    assert calls[("m_runner.tcl", "setup")] == ("unresolved", None)


def test_a_proc_the_global_namespace_declares_once_is_tcls_own_rule(tmp_path: Path) -> None:
    """One ``proc helper`` in the global namespace, in another file: a bare
    ``helper`` from a global proc and from a proc of a namespace both run it
    (the current namespace, then the global one). The language makes it
    visible without an import, and the mark (``same_module``) says so."""
    _write(tmp_path, {
        "lib.tcl": "proc helper {x} {\n    return $x\n}\n",
        "app.tcl": (
            "proc main {} {\n    helper 1\n}\n"
            "namespace eval plain {\n    proc useit {} {\n        helper 2\n    }\n}\n"
        ),
    })
    result = analyze_tcl(tmp_path)
    marks = sorted(
        (e.line, e.resolved_by, e.is_resolved)
        for e in result.edges if e.edge_type == "calls"
    )
    assert marks == [(2, "same_module", True), (6, "same_module", True)]


def test_a_bare_word_is_not_a_proc_of_a_namespace_it_does_not_name(tmp_path: Path) -> None:
    """``other 1`` from the global namespace is not ``util::other``: nothing
    in Tcl's lookup leads there without an import, so a fallback on a
    registry key of the bare word would bind it on a guess."""
    _write(tmp_path, {
        "main.tcl": "proc util::other {y} {\n    return $y\n}\nproc main {} {\n    other 1\n}\n",
    })
    assert _calls(tmp_path)[("main.tcl", "other")] == ("unresolved", None)
