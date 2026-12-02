# SPDX-License-Identifier: AGPL-3.0-or-later
"""A call through a function-local name bound once to a function reaches the
function (WI-riloj).

``h = real_target; h()`` inside a function emitted only the ``references``
edge for the read of ``real_target``: ``h`` is a local value, and a call of a
local value is refused (INV-foluz), so ``real_target`` read as uncalled from
there. Python makes a name assigned anywhere in a body local to the whole
body, so a name the body binds exactly once, by ``name = g``, holds ``g`` at
every call the body makes through it. The module-scope alias (WI-gulot)
chases the call the same way.

Refused, and pinned below: a name bound twice (or also a parameter, a loop
target, a lambda parameter, a ``global``), a value that names a parameter, and
a value that is not a function.
"""

from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_mainstream.py import extract_nodes

_SRC = '''\
def real_target():
    return 1

def other():
    return 2

CONST = 3
g = real_target

def via_local():
    h = real_target
    return h()

def via_nested():
    def inner():
        return 0
    k = inner
    return k()

def via_module_alias():
    m = g
    return m()

def control():
    return real_target()

def rebound():
    h = real_target
    h = other
    return h()

def param_too(h):
    h = real_target
    return h()

def rhs_is_param(real_target):
    h = real_target
    return h()

def not_a_function():
    h = CONST
    return h()

def lambda_shadow(xs):
    h = real_target
    return list(map(lambda h: h(), xs))

def global_decl():
    global gh
    gh = real_target
    return gh()

def many_forms(x):
    import os.path
    from os import sep as h2
    class Local:
        pass
    try:
        pass
    except ValueError as err:
        pass
    except KeyError:
        pass
    match x:
        case {"k": v, **rest}:
            pass
        case {"j": w}:
            pass
        case [*items]:
            pass
        case _:
            pass
    with open(x) as fh:
        pass
    for i in x:
        pass
    h = real_target
    return h()

def other_forms_bind_too(x):
    try:
        pass
    except ValueError as h:
        pass
    h = real_target
    return h()
'''


def _calls(tmp_path: Path) -> tuple[dict[str, str], dict[str, set[str]]]:
    f = tmp_path / "m.py"
    f.write_text(_SRC)
    res = extract_nodes(f)
    ids = {s.name: s.id for s in res.symbols}
    names = {s.id: s.name for s in res.symbols}
    out: dict[str, set[str]] = {}
    for e in res.edges:
        if e.edge_type == "calls" and e.src in names:
            out.setdefault(names[e.src], set()).add(names.get(e.dst, e.dst))
    return ids, out


class TestFunctionLocalAlias:
    def test_control_direct_call(self, tmp_path: Path) -> None:
        _, calls = _calls(tmp_path)
        assert "real_target" in calls.get("control", set())

    def test_local_alias_call_reaches_the_function(self, tmp_path: Path) -> None:
        _, calls = _calls(tmp_path)
        assert calls.get("via_local") == {"real_target"}

    def test_alias_of_a_nested_def(self, tmp_path: Path) -> None:
        _, calls = _calls(tmp_path)
        assert calls.get("via_nested") == {"via_nested.inner"} or calls.get(
            "via_nested"
        ) == {"inner"}

    def test_alias_of_a_module_alias(self, tmp_path: Path) -> None:
        _, calls = _calls(tmp_path)
        assert calls.get("via_module_alias") == {"real_target"}

    def test_other_binding_forms_leave_a_single_alias_alone(
        self, tmp_path: Path,
    ) -> None:
        _, calls = _calls(tmp_path)
        assert "real_target" in calls.get("many_forms", set())

    def test_a_name_bound_more_than_once_is_not_chased(self, tmp_path: Path) -> None:
        _, calls = _calls(tmp_path)
        for caller in (
            "rebound", "param_too", "lambda_shadow", "global_decl",
            "other_forms_bind_too",
        ):
            assert "real_target" not in calls.get(caller, set()), caller
            assert "other" not in calls.get(caller, set()), caller

    def test_a_value_naming_no_function_is_not_chased(self, tmp_path: Path) -> None:
        _, calls = _calls(tmp_path)
        assert "real_target" not in calls.get("rhs_is_param", set())
        assert "CONST" not in calls.get("not_a_function", set())


def test_local_alias_of_an_imported_function(tmp_path: Path) -> None:
    (tmp_path / "utils.py").write_text("def helper(p):\n    return p\n")
    (tmp_path / "main.py").write_text(
        "from utils import helper\n"
        "def caller():\n"
        "    h = helper\n"
        "    return h('x')\n"
    )
    out_path = tmp_path / "out.json"
    run_behavior_map(
        repo_root=tmp_path, out_path=out_path, include_sketch_precomputed=False
    )
    data = json.loads(out_path.read_text())
    target = next(
        n["id"] for n in data["nodes"]
        if n["name"] == "helper" and n["kind"] == "function"
    )
    caller = next(
        n["id"] for n in data["nodes"]
        if n["name"] == "caller" and n["kind"] == "function"
    )
    assert any(
        e["type"] == "calls" and e["src"] == caller and e["dst"] == target
        for e in data["edges"]
    )
