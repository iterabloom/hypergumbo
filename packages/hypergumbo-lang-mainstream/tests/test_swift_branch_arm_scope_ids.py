# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""A Swift branch arm is a scope label, by its keyword only (WI-lijuv part 1, decision C1).

``if a { struct L {} } else { struct L {} }`` declares two types; with no
label between them and their function they tied (swift-nio's
``SystemFileHandle.makePath`` in an ``if`` and its ``else``). An arm is
labelled ``if`` / ``else`` / ``guard`` / ``do`` / ``catch`` -- never by its
condition, never by an ordinal -- so two arms with one keyword in one scope
still tie (accepted by the ruling), and closures stay unlabelled.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
from hypergumbo_lang_mainstream.swift import analyze_swift

SOURCE = (
    "struct T {\n"
    "    func c(a: Bool, b: Bool) throws {\n"
    "        if a { struct L {} } else if b { struct L {} } else { struct L {} }\n"
    "        do { struct D {} } catch { struct D {} }\n"
    "        guard a else { struct G {}; return }\n"
    "        struct G {}\n"
    "        do { struct Twin {} }\n"
    "        do { struct Twin {} }\n"
    "    }\n"
    "}\n"
)


def _by_name(tmp_path: Path, source: str) -> dict[str, list[str | None]]:
    root = tmp_path / "a"
    root.mkdir()
    (root / "a.swift").write_text(source)
    out: dict[str, list[str | None]] = {}
    for sym in sorted(analyze_swift(root).symbols, key=lambda s: (s.span.start_line, s.span.start_col)):
        out.setdefault(sym.name, []).append(sym.stable_id)
    return out


def test_the_arms_of_an_if_chain_do_not_tie(tmp_path: Path) -> None:
    ids = _by_name(tmp_path, SOURCE)
    assert len(ids["L"]) == 3, ids
    assert len(set(ids["L"])) == 3


def test_a_do_body_and_its_catch_do_not_tie(tmp_path: Path) -> None:
    ids = _by_name(tmp_path, SOURCE)
    assert len(ids["D"]) == 2 and ids["D"][0] != ids["D"][1]


def test_a_guard_body_is_not_the_enclosing_body(tmp_path: Path) -> None:
    ids = _by_name(tmp_path, SOURCE)
    assert len(ids["G"]) == 2 and ids["G"][0] != ids["G"][1]


def test_two_arms_with_one_keyword_still_tie(tmp_path: Path) -> None:
    """No ordinal: two ``do`` blocks of one body share a label (accepted)."""
    ids = _by_name(tmp_path, SOURCE)
    assert len(ids["Twin"]) == 2 and ids["Twin"][0] == ids["Twin"][1]


def test_closures_stay_unlabelled(tmp_path: Path) -> None:
    """Control: the reader's lijuv fixture; a local of a closure and a local
    outside every arm hash what they did (``T.z`` in two ``run {}``)."""
    ids = _by_name(tmp_path, (
        "func run(_ body: () -> Void) { body() }\n"
        "struct T {\n"
        "    func f() { func h() {} }\n"
        "    func f() async { func h() {} }\n"
        "    func k() throws { func q() {} }\n"
        "    func k() { func q() {} }\n"
        "    func c() {\n"
        "        run { func z() {} }\n"
        "        run { func z() {} }\n"
        "        do { struct L {} }\n"
        "        do { struct L {} }\n"
        "    }\n"
        "}\n"
    ))
    assert ids["T.z"] == [f"{STABLE_ID_PREFIX}d569217d32efa6ff"] * 2
    assert ids["T.c"] == [f"{STABLE_ID_PREFIX}e6629b6ff0406c92"]
    assert len(ids["L"]) == 2 and ids["L"][0] == ids["L"][1]
    assert ids["L"][0] != f"{STABLE_ID_PREFIX}57ed7f3312b4aeed"  # now under ``do``
