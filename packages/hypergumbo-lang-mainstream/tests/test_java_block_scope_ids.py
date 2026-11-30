# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/java.py
"""Java scope labels for blocks (WI-nivap; stable-id scheme v21).

Form 3: a ``static {}`` initializer is a label (``static {}``), so the
members of an anonymous or local class in it no longer tie with those of the
same class in an instance ``{}`` initializer, which stays unlabelled and keeps
its ids.

Every test has a control: a declaration outside the labelled construct keeps
its id.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core.analyze.base import populate_kind_stable_ids
from hypergumbo_lang_mainstream.java import analyze_java


def _symbols(tmp_path: Path, source: str, sub: str = "a") -> list:
    """The analyzer run directly, paths made repo-relative and the backstop's
    table formula applied as the pipeline does (a type outside every
    labelled scope gets its id there)."""
    rel = "src/B.java"
    target = tmp_path / sub / rel
    target.parent.mkdir(parents=True)
    target.write_text(source)
    symbols = [s for s in analyze_java(tmp_path / sub).symbols
               if s.kind != "file" and s.path.endswith(rel)]
    for sym in symbols:
        sym.path = rel
    populate_kind_stable_ids(symbols)
    return symbols


def _ids(symbols: list, name: str) -> list:
    return [s.stable_id for s in sorted(symbols, key=lambda s: s.span.start_line) if s.name == name]


_INIT_BLOCKS = """package p;
class B {
    static {
        Runnable r = new Runnable() { public void run() {} };
        class L { void z() {} }
    }
    {
        Runnable r = new Runnable() { public void run() {} };
        class L { void z() {} }
    }
    void m() {}
}
"""

_INSTANCE_ONLY = """package p;
class B {
    {
        Runnable r = new Runnable() { public void run() {} };
        class L { void z() {} }
    }
    void m() {}
}
"""


def test_static_and_instance_initializer_members_do_not_tie(tmp_path: Path) -> None:
    syms = _symbols(tmp_path, _INIT_BLOCKS)
    for name in ("B.run", "B.L", "B.L.z"):
        ids = _ids(syms, name)
        assert len(ids) == 2, name
        assert None not in ids
        assert ids[0] != ids[1], name


def test_the_instance_initializer_keeps_its_ids(tmp_path: Path) -> None:
    both = _symbols(tmp_path, _INIT_BLOCKS, "a")
    instance = _symbols(tmp_path, _INSTANCE_ONLY, "b")
    for name in ("B.run", "B.L", "B.L.z"):
        assert _ids(both, name)[1] == _ids(instance, name)[0], name
    # Control: a member outside both blocks is untouched.
    assert _ids(both, "B.m") == _ids(instance, "B.m")


def test_an_instance_initializer_adds_no_label(tmp_path: Path) -> None:
    """The instance block's ``r = new Runnable() {...}`` has the chain a field
    ``r`` initialised the same way has (``B``, ``r``, ``new Runnable``): the
    block adds no label, so its members hash what they did before v21."""
    instance = _symbols(tmp_path, _INSTANCE_ONLY, "a")
    field = _symbols(tmp_path, """package p;
class B {
    Runnable r = new Runnable() { public void run() {} };
    void m() {}
}
""", "b")
    assert _ids(instance, "B.run") == _ids(field, "B.run")
