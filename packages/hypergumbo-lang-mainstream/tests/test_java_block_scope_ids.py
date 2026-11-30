# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/java.py
"""Java scope labels for blocks (WI-nivap; stable-id scheme v21).

Form 3: a ``static {}`` initializer is a label (``static {}``), so the
members of an anonymous or local class in it no longer tie with those of the
same class in an instance ``{}`` initializer, which stays unlabelled and keeps
its ids.

Form 2, decision C1: a branch arm is a label by its keyword alone (``if``,
``else``, ``try``, ``catch``, ``finally``, ``{}`` for a plain block), so
same-named local classes in two arms of one method no longer tie; loops,
``switch`` and closures are no label.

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


_ARMS = """package p;
class B {
    void n(boolean c) {
        if (c) {
            class L { void z() {} }
        } else if (!c) {
            class L { void z() {} }
        } else {
            class L { void z() {} }
        }
    }
    void t() {
        try {
            class T { void y() {} }
        } catch (RuntimeException e) {
            class T { void y() {} }
        } finally {
            class T { void y() {} }
        }
    }
    void k() {
        {
            class K { void x() {} }
        }
        class K { void x() {} }
    }
    void a(boolean c, java.util.concurrent.ExecutorService ex) {
        if (c) ex.submit(new Runnable() { public void run() {} });
        else ex.submit(new Runnable() { public void run() {} });
    }
}
"""


def test_branch_arms_label_what_they_declare(tmp_path: Path) -> None:
    """Decision C1: an ``if`` / ``else`` arm, a ``try`` block, a ``catch`` and
    a ``finally`` clause and a plain block are labels, by keyword only, so
    same-named local classes (and their members) in two arms of one method no
    longer tie; neither do anonymous classes in a braceless ``if`` / ``else``."""
    syms = _symbols(tmp_path, _ARMS)
    for name, count in (("B.L", 3), ("B.L.z", 3), ("B.T", 3), ("B.T.y", 3),
                        ("B.K", 2), ("B.K.x", 2), ("B.run", 2)):
        ids = _ids(syms, name)
        assert len(ids) == count, name
        assert None not in ids
        assert len(set(ids)) == count, name


def test_the_label_is_the_keyword_not_the_condition(tmp_path: Path) -> None:
    """``if (a)`` and ``if (b)``: the condition text is not hashed, so editing
    it moves nothing; and ``catch (IOException e)`` hashes as any ``catch``."""
    one = _symbols(tmp_path, """package p;
class B {
    void n(boolean a) {
        if (a) { class L {} }
        try { } catch (RuntimeException e) { class C {} }
    }
}
""", "a")
    two = _symbols(tmp_path, """package p;
class B {
    void n(boolean a) {
        if (a && !a) { class L {} }
        try { } catch (IllegalStateException x) { class C {} }
    }
}
""", "b")
    assert _ids(one, "B.L") == _ids(two, "B.L")
    assert _ids(one, "B.C") == _ids(two, "B.C")


def test_a_declaration_in_no_arm_keeps_its_id(tmp_path: Path) -> None:
    """Control: a local class directly in a method body, in a loop body and
    in an unbound lambda (a closure stays unlabelled) has the chain it had,
    so the loop's and the lambda's twin of the body's ``P`` tie with it as
    before (C1 names if/else, try/catch/finally and plain blocks only)."""
    head = "package p;\nclass B {\n    void m(java.util.concurrent.ExecutorService ex) {\n"
    tail = "    }\n}\n"
    body = _symbols(tmp_path, head + "        class P { void q() {} }\n" + tail, "a")
    loop = _symbols(tmp_path, head + "        for (;;) { class P { void q() {} } }\n" + tail, "b")
    lam = _symbols(tmp_path, head + "        ex.submit(() -> { class P { void q() {} } });\n" + tail, "c")
    for name in ("B.P", "B.P.q"):
        assert _ids(body, name) == _ids(loop, name) == _ids(lam, name), name


def test_an_if_condition_is_no_arm(tmp_path: Path) -> None:
    """Control: an anonymous class written in an ``if`` CONDITION is scoped by
    the method as before, like the same expression as a statement."""
    head = "package p;\nclass B {\n    void m(java.util.concurrent.ExecutorService ex) {\n"
    tail = "    }\n}\n"
    run = "ex.submit(new Runnable() { public void run() {} })"
    cond = _symbols(tmp_path, head + f"        if ({run} != null) {{ }}\n" + tail, "a")
    stmt = _symbols(tmp_path, head + f"        {run};\n" + tail, "b")
    assert _ids(cond, "B.run") == _ids(stmt, "B.run")
    assert None not in _ids(cond, "B.run")
