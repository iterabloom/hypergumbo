# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""``async`` tells two Swift overloads apart in every id they reach (WI-lijuv part 2).

Swift overloads ``func f()`` with ``func f() async``. Their own stable ids
differed by the typed formula's ``async`` slot, but the scope label of what
they declare did not carry it, so a local ``func h()`` in each tied; and a
protocol's requirements ``func shutdown()`` / ``func shutdown() async`` tied
on their own ids, the requirement emitter passing no ``async`` (vapor's
``Server.start`` / ``Server.shutdown``). A sync callable's label and a sync
requirement's id are what they were.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
from hypergumbo_lang_mainstream.swift import analyze_swift

SOURCE = (
    "protocol Server {\n"
    "    func shutdown()\n"
    "    func shutdown() async\n"
    "    func start(address: Int?) throws\n"
    "    func start(address: Int?) async throws\n"
    "}\n"
    "struct T {\n"
    "    func f() { func h() {} }\n"
    "    func f() async { func h() {} }\n"
    "}\n"
)


def _by_line(tmp_path: Path) -> dict[tuple[str, int], str]:
    root = tmp_path / "a"
    root.mkdir()
    (root / "a.swift").write_text(SOURCE)
    return {
        (s.name, s.span.start_line): s.stable_id
        for s in analyze_swift(root).symbols if s.kind != "file"
    }


def test_the_locals_of_a_sync_and_an_async_overload_differ(tmp_path: Path) -> None:
    ids = _by_line(tmp_path)
    assert ("T.h", 8) in ids and ("T.h", 9) in ids, sorted(ids)
    assert ids[("T.h", 8)] != ids[("T.h", 9)]


def test_the_sync_overloads_local_keeps_its_id(tmp_path: Path) -> None:
    """Control: no ``async``, no new label word."""
    ids = _by_line(tmp_path)
    assert ids[("T.h", 8)] == f"{STABLE_ID_PREFIX}0754e5404cf2466f"


def test_sync_and_async_requirements_differ(tmp_path: Path) -> None:
    ids = _by_line(tmp_path)
    assert ids[("Server.shutdown", 2)] != ids[("Server.shutdown", 3)]
    assert ids[("Server.start", 4)] != ids[("Server.start", 5)]


def test_a_sync_requirement_keeps_its_id(tmp_path: Path) -> None:
    """Control: the sync requirement hashes what it did."""
    ids = _by_line(tmp_path)
    assert ids[("Server.shutdown", 2)] == f"{STABLE_ID_PREFIX}472559ec27d41247"
    assert ids[("Server.start", 4)] == f"{STABLE_ID_PREFIX}0f9f3ce9fb6b2bed"
