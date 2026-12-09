# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which Solidity functions are public API (``is_exported``).

- ``external`` and ``public`` functions are callable from outside their
  contract (a transaction, another contract): exported. An interface's
  functions are written ``external``.
- A LIBRARY's ``internal`` function is the library's API: the compiler copies
  it into every contract that calls it, and a library whose every function is
  ``internal`` is the common form. It is exported, its visibility stays
  ``internal`` as written, and the analyzer records where it is exported to
  (``meta["export_scope"] == "library"``), the positive fact that lets the
  flag stand at a non-public visibility.
- A contract's ``internal`` and any ``private`` function is not exported.
- A function with no visibility written (a file-level free function) is left
  unobserved: ``None``.

``dead-code-maybe`` seeds its walk from exported symbols by default, so the
flag decides whether an uncalled library function is listed as dead.
"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from hypergumbo_core.cli import build_parser, cmd_dead_code_maybe, run_behavior_map
from hypergumbo_core.ir import Symbol
from hypergumbo_lang_extended1.solidity import analyze_solidity

SOURCE = """\
pragma solidity ^0.8.0;

interface IVault {
    function deposit(uint256 amount) external;
}

library MathLib {
    function max(uint256 a, uint256 b) internal pure returns (uint256) {
        return a > b ? a : helper(a, b);
    }
    function helper(uint256 a, uint256 b) private pure returns (uint256) {
        return b;
    }
    function hidden(uint256 a) private pure returns (uint256) {
        return a;
    }
    function linked(uint256 a) public pure returns (uint256) {
        return a;
    }
    function viaAbi(uint256 a) external pure returns (uint256) {
        return a;
    }
}

contract Vault is IVault {
    function deposit(uint256 amount) external override {
        _record(amount);
    }
    function total() public view returns (uint256) {
        return 0;
    }
    function _record(uint256 amount) internal {
    }
    function _unused(uint256 amount) internal {
    }
    function _secret() private {
    }
}

function freeFunction(uint256 a) pure returns (uint256) {
    return a;
}
"""


def _callables(tmp_path: Path) -> dict[str, Symbol]:
    (tmp_path / "V.sol").write_text(SOURCE)
    found = {s.name: s for s in analyze_solidity(tmp_path).symbols
             if s.kind in ("function", "method")}
    assert len(found) == 12, sorted(found)
    return found


def test_external_and_public_functions_are_exported(tmp_path: Path) -> None:
    found = _callables(tmp_path)
    assert found["IVault.deposit"].is_exported is True
    assert found["Vault.deposit"].is_exported is True
    assert found["Vault.total"].is_exported is True
    assert found["MathLib.linked"].is_exported is True
    assert found["MathLib.viaAbi"].is_exported is True
    for name in ("IVault.deposit", "Vault.deposit", "Vault.total", "MathLib.linked",
                 "MathLib.viaAbi"):
        assert "export_scope" not in (found[name].meta or {}), name


def test_a_librarys_internal_function_is_exported_to_the_librarys_users(tmp_path: Path) -> None:
    found = _callables(tmp_path)
    assert found["MathLib.max"].is_exported is True
    assert (found["MathLib.max"].meta or {}).get("export_scope") == "library"
    # The visibility it was written with is kept: finalize reads it from here.
    assert "internal" in found["MathLib.max"].modifiers


def test_private_and_contract_internal_functions_are_not_exported(tmp_path: Path) -> None:
    found = _callables(tmp_path)
    for name in ("MathLib.helper", "MathLib.hidden", "Vault._record", "Vault._unused",
                 "Vault._secret"):
        assert found[name].is_exported is False, name
        assert "export_scope" not in (found[name].meta or {}), name


def test_a_function_with_no_visibility_written_is_left_unobserved(tmp_path: Path) -> None:
    assert _callables(tmp_path)["freeFunction"].is_exported is None


def test_internal_written_outside_any_library_is_not_a_library_api(tmp_path: Path) -> None:
    """The compiler refuses a visibility on a free function; the grammar reads
    it. ``internal`` with no library around it is ``internal`` and no more."""
    (tmp_path / "F.sol").write_text(
        "function loose(uint256 a) internal pure returns (uint256) {\n    return a;\n}\n")
    found = {s.name: s for s in analyze_solidity(tmp_path).symbols if s.kind == "function"}
    assert found["loose"].is_exported is False
    assert "internal" in found["loose"].modifiers
    assert "export_scope" not in (found["loose"].meta or {})


def test_the_flag_moves_no_stable_id(tmp_path: Path) -> None:
    """The flag and the meta fact are no input of an identity."""
    found = _callables(tmp_path)
    assert found["MathLib.max"].stable_id is not None
    other = tmp_path / "other"
    other.mkdir()
    (other / "V.sol").write_text(SOURCE.replace("library MathLib", "contract MathLib"))
    as_contract = {s.name: s for s in analyze_solidity(other).symbols}
    assert as_contract["MathLib.max"].is_exported is False
    assert as_contract["MathLib.max"].stable_id == found["MathLib.max"].stable_id


def test_in_the_map_the_library_function_is_exported_and_still_internal(tmp_path: Path) -> None:
    (tmp_path / "V.sol").write_text(SOURCE)
    map_file = tmp_path / "map.json"
    run_behavior_map(repo_root=tmp_path, out_path=map_file, include_sketch_precomputed=False)
    nodes = {n["name"]: n for n in json.loads(map_file.read_text())["nodes"]
             if n.get("kind") in ("function", "method")}
    assert nodes["MathLib.max"]["visibility"] == "internal"
    assert nodes["MathLib.max"]["supply_chain"]["is_exported"] is True
    assert nodes["MathLib.max"]["meta"]["export_scope"] == "library"
    assert nodes["Vault.deposit"]["supply_chain"]["is_exported"] is True
    assert nodes["IVault.deposit"]["supply_chain"]["is_exported"] is True
    # Controls: a contract's internal function and a private one are cleared.
    assert nodes["Vault._unused"]["visibility"] == "internal"
    assert nodes["Vault._unused"]["supply_chain"]["is_exported"] is False
    assert nodes["MathLib.hidden"]["supply_chain"]["is_exported"] is False


def test_an_uncalled_library_function_is_no_dead_code_candidate(tmp_path: Path) -> None:
    (tmp_path / "V.sol").write_text(SOURCE)
    map_file = tmp_path / "map.json"
    run_behavior_map(repo_root=tmp_path, out_path=map_file, include_sketch_precomputed=False)
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(io.StringIO()):
        assert cmd_dead_code_maybe(build_parser().parse_args([
            "dead-code-maybe", str(tmp_path), "--input", str(map_file), "--format", "json",
        ])) == 0
    dead = {c["name"] for c in json.loads(out.getvalue())["dead_candidates"]}
    for exported in ("MathLib.max", "MathLib.linked", "MathLib.viaAbi", "Vault.deposit",
                     "Vault.total", "IVault.deposit"):
        assert exported not in dead, dead
    # ``helper`` is private and reached from the exported ``max``.
    assert "MathLib.helper" not in dead, dead
    # Controls: what nothing exported reaches stays a candidate.
    assert {"MathLib.hidden", "Vault._unused", "Vault._secret"} <= dead, dead
