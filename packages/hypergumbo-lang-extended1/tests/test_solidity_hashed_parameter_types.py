# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/solidity.py
"""A Solidity callable hashes its parameter TYPES; an event hashes them too.

The hashed signature read only ``parameter`` children, each whole, name
included: an event's parameters are ``event_parameter`` nodes, so overloaded
events (``event E(uint a)`` / ``event E(address a)``) hashed ``()`` and tied,
and renaming ``amount`` to ``value`` moved a function's, modifier's and
constructor's stable id. Every other typed language leaves a parameter's name
out. ``Symbol.signature`` (what a reader sees) keeps the names.
(history: WI-tufih, stable-id scheme v21)
"""
from pathlib import Path

from hypergumbo_lang_extended1.solidity import analyze_solidity


def _ids(tmp_path: Path, sub: str, source: str) -> dict:
    root = tmp_path / sub
    root.mkdir()
    (root / "c.sol").write_text(source)
    return {
        (s.kind, s.name, s.span.start_line): s for s in analyze_solidity(root).symbols
    }


EVENTS = """\
pragma solidity ^0.8.0;
contract C {
    event E(uint a);
    event E(address a);
    event E(uint indexed a);
}
"""


def test_overloaded_events_have_distinct_ids(tmp_path: Path) -> None:
    events = [s for s in _ids(tmp_path, "a", EVENTS).values() if s.kind == "event"]
    assert len(events) == 3
    assert len({s.stable_id for s in events}) == 3


def _named(names: tuple[str, str, str]) -> str:
    amount, to, ok = names
    return (
        "pragma solidity ^0.8.0;\ncontract C {\n"
        f"    event Sent(address indexed {to}, uint256 {amount});\n"
        f"    modifier m(uint {amount}) {{ _; }}\n"
        f"    constructor(uint {amount}) {{}}\n"
        f"    function f(uint256 {amount}, address payable {to}) public returns (bool {ok}) {{}}\n"
        f"    function g(uint256[] memory {amount}) internal {{}}\n"
        "}\n"
    )


def test_renaming_a_parameter_moves_no_id(tmp_path: Path) -> None:
    before = _ids(tmp_path, "a", _named(("amount", "to", "ok")))
    after = _ids(tmp_path, "b", _named(("value", "dest", "done")))
    assert set(before) == set(after)
    callables = [k for k in before if k[0] in ("event", "modifier", "constructor", "method")]
    assert len(callables) == 5
    assert {k: before[k].stable_id for k in callables} == {
        k: after[k].stable_id for k in callables
    }
    # The signature a reader sees keeps the names.
    f = next(s for k, s in after.items() if k[1] == "C.f")
    assert "dest" in (f.signature or "")


def test_a_type_change_still_moves_the_id(tmp_path: Path) -> None:
    """Control: the types are hashed (a ``uint`` -> ``address`` edit moves)."""
    before = _ids(tmp_path, "a", _named(("amount", "to", "ok")))
    after = _ids(
        tmp_path, "b",
        _named(("amount", "to", "ok")).replace("uint256 amount, address", "address amount, address"),
    )
    key = next(k for k in before if k[1] == "C.f")
    assert before[key].stable_id != after[key].stable_id


def test_a_return_type_change_moves_the_id(tmp_path: Path) -> None:
    """Control: a function's return types are hashed, their names not."""
    base = _named(("amount", "to", "ok"))
    before = _ids(tmp_path, "a", base)
    retyped = _ids(tmp_path, "b", base.replace("returns (bool ok)", "returns (uint256 ok)"))
    key = next(k for k in before if k[1] == "C.f")
    assert before[key].stable_id != retyped[key].stable_id
