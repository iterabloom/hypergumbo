# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/solidity.py
"""The call resolver and the stable-id hash read one alias vocabulary.

The resolver compared a receiver's declared type with a ``using``-attached
library function's first parameter through its own alias table
(``uint``/``int``/``address payable``), while the hash folded the five
aliases the Solidity documentation names (``uint``, ``int``, ``ufixed``,
``fixed``, ``byte``). ``fixed v; v.g()`` therefore did not see that
``g(fixed128x18)`` is a function of ``v``'s type. The resolver's table is now
the hashing table plus the one fold only the resolver makes: an ``address
payable`` receiver is an ``address`` one. (history: WI-zagon part 5)
"""
from pathlib import Path

from hypergumbo_lang_extended1.solidity import analyze_solidity

SOURCE = """\
pragma solidity ^0.8.0;

library Fx {
    function g(fixed128x18 x) internal pure returns (uint256) { return 1; }
}

library Ux {
    function g(uint256 x) internal pure returns (uint256) { return 2; }
}

contract C {
    using Fx for *;
    using Ux for *;
    fixed v;
    uint w;
    int z;

    function h() public view returns (uint256) {
        return v.g() + w.g() + z.g();
    }
}
"""


def _calls(tmp_path: Path) -> list[tuple[str, str]]:
    (tmp_path / "c.sol").write_text(SOURCE)
    result = analyze_solidity(tmp_path)
    names = {s.id: s.name for s in result.symbols}
    return sorted(
        (names[e.src], names[e.dst])
        for e in result.edges
        if e.edge_type == "calls" and e.src in names and e.dst in names
    )


def test_a_fixed_receiver_fits_a_fixed128x18_parameter(tmp_path: Path) -> None:
    calls = _calls(tmp_path)
    assert ("C.h", "Fx.g") in calls
    # Control: ``uint`` already folded to ``uint256`` in the resolver.
    assert ("C.h", "Ux.g") in calls
    # ``int`` fits neither library's ``g``: two libraries tie, no edge.
    assert len(calls) == 2, calls


def test_an_address_payable_receiver_fits_an_address_parameter(
    tmp_path: Path,
) -> None:
    """The resolver-only fold: ``address payable`` converts to ``address``."""
    (tmp_path / "p.sol").write_text("""\
pragma solidity ^0.8.0;

library A {
    function pay(address a) internal pure returns (uint256) { return 1; }
}

library B {
    function pay(uint256 a) internal pure returns (uint256) { return 2; }
}

contract P {
    using A for *;
    using B for *;
    address payable owner;

    function h() public view returns (uint256) {
        return owner.pay();
    }
}
""")
    result = analyze_solidity(tmp_path)
    names = {s.id: s.name for s in result.symbols}
    calls = [
        (names[e.src], names[e.dst]) for e in result.edges
        if e.edge_type == "calls" and e.src in names and e.dst in names
    ]
    assert calls == [("P.h", "A.pay")]
