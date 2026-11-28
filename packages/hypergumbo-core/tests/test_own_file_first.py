# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/own_file_first.py
"""A name several files declare is the caller's own file's, or nobody's."""
from __future__ import annotations

import pytest

from hypergumbo_core.ir import Span, Symbol
from hypergumbo_core.own_file_first import declaration_meant, record_declaration


def _proc(name: str, path: str, line: int = 1) -> Symbol:
    return Symbol(
        id=f"tcl:{path}:{line}-{line + 2}:{name}:function", name=name, kind="function",
        language="tcl", path=path, span=Span(start_line=line, end_line=line + 2, start_col=0, end_col=0),
        origin="test", origin_run_id="test-run",
    )


@pytest.mark.parametrize("order", [("a.tcl", "z.tcl"), ("z.tcl", "a.tcl")])
def test_the_callers_own_file_wins_whichever_file_was_read_last(order: tuple[str, str]) -> None:
    registry: dict[str, Symbol] = {}
    procs = {path: _proc("setup", path) for path in order}
    for path in order:
        record_declaration(registry, "setup", procs[path])
    assert declaration_meant(registry, "setup", "a.tcl") == (procs["a.tcl"], True)
    assert declaration_meant(registry, "setup", "z.tcl") == (procs["z.tcl"], True)
    # A third file cannot tell: declared, and no declaration is meant.
    assert declaration_meant(registry, "setup", "m.tcl") == (None, True)
    # Existing readers of the registry still find a declaration under the key.
    assert registry["setup"] is procs[order[1]]


def test_one_declaration_is_the_answer_from_any_file() -> None:
    registry: dict[str, Symbol] = {}
    helper = _proc("helper", "lib.tcl")
    record_declaration(registry, "helper", helper)
    assert declaration_meant(registry, "helper", "app.tcl") == (helper, True)
    assert declaration_meant(registry, "missing", "app.tcl") == (None, False)


def test_a_second_declaration_in_one_file_replaces_the_first() -> None:
    """Within a file the later definition wins, and that is no tie: another
    file still gets it."""
    registry: dict[str, Symbol] = {}
    first, second = _proc("f", "a.tcl", 1), _proc("f", "a.tcl", 10)
    record_declaration(registry, "f", first)
    record_declaration(registry, "f", second)
    assert declaration_meant(registry, "f", "a.tcl") == (second, True)
    assert declaration_meant(registry, "f", "b.tcl") == (second, True)
