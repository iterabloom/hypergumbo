# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/solidity.py
"""A type a contract declares is that contract's name, not the file's.

The file's declared-type set held every struct, enum and value type of the
file, so a ``struct T`` in contract ``A`` kept every ``T`` of the file as
written, also in contract ``B``, where ``T`` means the imported one: adding
an unrelated ``contract A { struct T {...} }`` moved ``B.f``'s stable id. The
set is now per contract: the file's own top-level declarations, the
contract's own types and those of its bases in the file.
(history: WI-zagon part 4, stable-id scheme v21)
"""
from pathlib import Path

from hypergumbo_lang_extended1.solidity import analyze_solidity

HEAD = 'pragma solidity ^0.8.0;\nimport {T} from "./L.sol";\n'
B = "contract B {\n    function f(T memory x) public {}\n}\n"
A = "contract A {\n    struct T { uint256 v; }\n    function g(T memory x) public {}\n}\n"


def _sym(tmp_path: Path, sub: str, source: str, name: str):
    root = tmp_path / sub
    root.mkdir()
    (root / "c.sol").write_text(source)
    return next(s for s in analyze_solidity(root).symbols if s.name == name)


def test_another_contracts_struct_does_not_move_an_id(tmp_path: Path) -> None:
    alone = _sym(tmp_path, "a", HEAD + B, "B.f")
    beside = _sym(tmp_path, "b", HEAD + A + B, "B.f")
    assert alone.stable_id == beside.stable_id


def test_a_contracts_own_struct_keeps_its_name(tmp_path: Path) -> None:
    """Control: in ``A`` the struct is ``A``'s own ``T``, whatever is imported."""
    imported = _sym(tmp_path, "a", HEAD + A, "A.g")
    plain = _sym(tmp_path, "b", "pragma solidity ^0.8.0;\n" + A, "A.g")
    assert imported.stable_id == plain.stable_id


def test_a_base_contracts_struct_is_the_derived_contracts_too(tmp_path: Path) -> None:
    derived = "contract D is A {\n    function h(T memory x) public {}\n}\n"
    imported = _sym(tmp_path, "a", HEAD + A + derived, "D.h")
    plain = _sym(tmp_path, "b", "pragma solidity ^0.8.0;\n" + A + derived, "D.h")
    assert imported.stable_id == plain.stable_id


def test_a_member_of_a_contracts_struct(tmp_path: Path) -> None:
    """A struct member's type is read in its contract's scope too."""
    src = "contract A {\n    struct T { uint256 v; }\n    struct S { T t; }\n}\n"
    imported = _sym(tmp_path, "a", HEAD + src, "A.S.t")
    plain = _sym(tmp_path, "b", "pragma solidity ^0.8.0;\n" + src, "A.S.t")
    assert imported.stable_id == plain.stable_id
