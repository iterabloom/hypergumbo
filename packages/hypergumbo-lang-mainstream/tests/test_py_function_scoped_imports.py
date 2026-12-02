# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
"""An import written inside a function binds its name in that function.

Python makes ``import x as y`` / ``from x import y as z`` inside a ``def`` a
local of that function (and of the functions nested in it). The analyzer kept
one import table per file, filled in walk order, so two functions that bound
the same local name to different modules shared whichever came last: a
``json.dumps`` call was named ``pickle.dumps`` because another function
imported ``pickle``'s ``dumps`` under the same alias.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.py import analyze_python

_MODULE = """\
import shutil as sh


def context():
    from json import dumps as enc
    return enc({})


def field():
    from pickle import dumps as enc
    return enc({})


def plain():
    import os.path as p
    return p.join("a")


def other():
    import posixpath as p
    return p.join("b")


def outer():
    import json as j

    def inner():
        return j.loads("1")
    return inner


def mixed():
    from csv import reader as only_here
    sh.copy("a", "b")
    return only_here([])


class Holder:
    import gzip as gz

    def use(self):
        return gz.open("f")
"""


def _calls(tmp_path: Path) -> dict[str, list[str]]:
    (tmp_path / "m.py").write_text(_MODULE)
    result = analyze_python(tmp_path)
    out: dict[str, list[str]] = {}
    for e in result.edges:
        if e.edge_type == "calls":
            out.setdefault(e.src.split(":")[-2], []).append(e.dst)
    return out


def _named(calls: dict[str, list[str]], caller: str, name: str) -> str:
    hits = [d for d in calls.get(caller, []) if f":{name}:" in d]
    assert len(hits) == 1, (caller, name, calls.get(caller))
    return hits[0]


def test_each_function_sees_its_own_import(tmp_path: Path) -> None:
    calls = _calls(tmp_path)
    assert ":json:" in _named(calls, "context", "dumps"), calls["context"]
    assert ":pickle:" in _named(calls, "field", "dumps"), calls["field"]
    assert ":os.path:" in _named(calls, "plain", "join"), calls["plain"]
    assert ":posixpath:" in _named(calls, "other", "join"), calls["other"]


def test_a_nested_function_sees_the_enclosing_functions_import(tmp_path: Path) -> None:
    calls = _calls(tmp_path)
    assert ":json:" in _named(calls, "outer.inner", "loads"), calls


def test_module_and_unambiguous_local_imports_still_name_their_module(tmp_path: Path) -> None:
    """Control: a module-level import, and a function-local one whose name has
    one meaning in the file, name their module as before."""
    calls = _calls(tmp_path)
    assert ":shutil:" in _named(calls, "mixed", "copy"), calls["mixed"]
    assert ":csv:" in _named(calls, "mixed", "reader"), calls["mixed"]


def test_an_import_in_a_class_body_binds_for_the_file_as_before(tmp_path: Path) -> None:
    """Control: an import written in a class body (not in a function) is read
    as file-wide, as before."""
    calls = _calls(tmp_path)
    assert ":gzip:" in _named(calls, "Holder.use", "open"), calls
