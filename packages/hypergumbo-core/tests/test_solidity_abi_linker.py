# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the Solidity ABI bridge linker.

Covers: Solidity function export detection, TypeScript/JavaScript ethers.js and
viem contract call patterns, edge creation between TS/JS callers and Solidity
function definitions, and registry integration.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import resolved_by
from hypergumbo_core.ir import AnalysisRun, Edge, Span, Symbol


def _make_span(start: int = 1, end: int = 1) -> Span:
    return Span(start_line=start, end_line=end, start_col=0, end_col=0)


def _make_sol_sym(
    name: str,
    path: str = "contracts/Token.sol",
    kind: str = "function",
    start_line: int = 1,
) -> Symbol:
    """Create a Solidity symbol."""
    return Symbol(
        id=f"solidity:{path}:{start_line}-{start_line}:{name}:{kind}",
        name=name,
        kind=kind,
        language="solidity",
        path=path,
        span=_make_span(start_line, start_line),
    )


def _make_ts_sym(
    name: str,
    path: str = "scripts/deploy.ts",
    language: str = "typescript",
    kind: str = "function",
    start_line: int = 1,
) -> Symbol:
    """Create a TypeScript/JavaScript symbol."""
    return Symbol(
        id=f"{language}:{path}:{start_line}-{start_line}:{name}:{kind}",
        name=name,
        kind=kind,
        language=language,
        path=path,
        span=_make_span(start_line, start_line),
    )


class TestCollectSolidityFunctions:
    """Tests for _collect_solidity_functions internal function."""

    def test_basic_function(self) -> None:
        """Detects Solidity function symbols."""
        from hypergumbo_core.linkers.solidity_abi import _collect_solidity_functions

        sym = _make_sol_sym("transfer")
        result = _collect_solidity_functions([sym])
        assert "transfer" in result
        assert sym in result["transfer"]

    def test_ignores_non_function_kinds(self) -> None:
        """Skips Solidity contracts, events, modifiers."""
        from hypergumbo_core.linkers.solidity_abi import _collect_solidity_functions

        contract = _make_sol_sym("Token", kind="contract")
        event = _make_sol_sym("Transfer", kind="event")
        modifier = _make_sol_sym("onlyOwner", kind="modifier")
        func = _make_sol_sym("transfer")
        result = _collect_solidity_functions([contract, event, modifier, func])
        assert "Token" not in result
        assert "Transfer" not in result
        assert "onlyOwner" not in result
        assert "transfer" in result

    def test_ignores_non_solidity(self) -> None:
        """Skips non-Solidity symbols."""
        from hypergumbo_core.linkers.solidity_abi import _collect_solidity_functions

        ts_func = _make_ts_sym("transfer")
        result = _collect_solidity_functions([ts_func])
        assert "transfer" not in result

    def test_multiple_overloads(self) -> None:
        """Groups overloaded functions under the same name."""
        from hypergumbo_core.linkers.solidity_abi import _collect_solidity_functions

        f1 = _make_sol_sym("transfer", start_line=10)
        f2 = _make_sol_sym("transfer", path="contracts/ERC20.sol", start_line=20)
        result = _collect_solidity_functions([f1, f2])
        assert len(result["transfer"]) == 2

    def test_qualified_name_also_indexed_unqualified(self) -> None:
        """Qualified names (Contract.function) also indexed by short name."""
        from hypergumbo_core.linkers.solidity_abi import _collect_solidity_functions

        sym = _make_sol_sym("PermissionManager._grant")
        result = _collect_solidity_functions([sym])
        # Should be indexed under both qualified and unqualified names
        assert "PermissionManager._grant" in result
        assert "_grant" in result
        assert sym in result["_grant"]

    def test_unqualified_name_not_duplicated(self) -> None:
        """Simple names (no dot) should not create duplicate entries."""
        from hypergumbo_core.linkers.solidity_abi import _collect_solidity_functions

        sym = _make_sol_sym("transfer")
        result = _collect_solidity_functions([sym])
        assert len(result["transfer"]) == 1


class TestScanContractCalls:
    """Tests for _scan_contract_calls internal function."""

    def test_ethers_method_call(self, tmp_path: Path) -> None:
        """Detects contract.method() ethers.js pattern."""
        from hypergumbo_core.linkers.solidity_abi import _scan_contract_calls

        ts_file = tmp_path / "deploy.ts"
        ts_file.write_text(
            "const tx = await dao.execute(callId, actions, allowFailureMap);\n"
        )
        result = _scan_contract_calls(tmp_path, {"execute"})
        assert ("deploy.ts", "execute") in {
            (r[0], r[1]) for r in result
        }

    def test_viem_read_contract(self, tmp_path: Path) -> None:
        """Detects viem readContract({ functionName: 'foo' }) pattern."""
        from hypergumbo_core.linkers.solidity_abi import _scan_contract_calls

        ts_file = tmp_path / "client.ts"
        ts_file.write_text(
            "const balance = await readContract({\n"
            "  address: tokenAddr,\n"
            "  abi: ERC20_ABI,\n"
            "  functionName: 'balanceOf',\n"
            "  args: [userAddr],\n"
            "});\n"
        )
        result = _scan_contract_calls(tmp_path, {"balanceOf"})
        assert ("client.ts", "balanceOf") in {
            (r[0], r[1]) for r in result
        }

    def test_viem_write_contract(self, tmp_path: Path) -> None:
        """Detects viem writeContract({ functionName: 'foo' }) pattern."""
        from hypergumbo_core.linkers.solidity_abi import _scan_contract_calls

        ts_file = tmp_path / "client.ts"
        ts_file.write_text(
            'await writeContract({ functionName: "transfer", args: [to, amt] });\n'
        )
        result = _scan_contract_calls(tmp_path, {"transfer"})
        assert ("client.ts", "transfer") in {
            (r[0], r[1]) for r in result
        }

    def test_no_false_positive_for_non_contract_methods(
        self, tmp_path: Path
    ) -> None:
        """Does not match method calls when the name is not a Solidity function."""
        from hypergumbo_core.linkers.solidity_abi import _scan_contract_calls

        ts_file = tmp_path / "util.ts"
        ts_file.write_text("console.log('hello');\narray.push(1);\n")
        # Only "transfer" is a known Solidity function name
        result = _scan_contract_calls(tmp_path, {"transfer"})
        assert len(result) == 0

    def test_skips_sol_files(self, tmp_path: Path) -> None:
        """Does not scan .sol files for contract calls."""
        from hypergumbo_core.linkers.solidity_abi import _scan_contract_calls

        sol_file = tmp_path / "Token.sol"
        sol_file.write_text("token.transfer(to, amount);\n")
        result = _scan_contract_calls(tmp_path, {"transfer"})
        assert len(result) == 0

    def test_multiple_calls_in_one_file(self, tmp_path: Path) -> None:
        """Detects multiple contract calls in the same file."""
        from hypergumbo_core.linkers.solidity_abi import _scan_contract_calls

        ts_file = tmp_path / "deploy.ts"
        ts_file.write_text(
            "await contract.approve(spender, amount);\n"
            "await contract.transfer(to, amount);\n"
        )
        result = _scan_contract_calls(tmp_path, {"approve", "transfer"})
        names = {r[1] for r in result}
        assert "approve" in names
        assert "transfer" in names


class TestLinkSolidityAbi:
    """Integration tests for link_solidity_abi."""

    def test_basic_link(self, tmp_path: Path) -> None:
        """Creates abi_call edge from TS call to Solidity function."""
        from hypergumbo_core.linkers.solidity_abi import link_solidity_abi

        sol_func = _make_sol_sym("transfer")
        ts_func = _make_ts_sym("deploy")

        ts_file = tmp_path / "scripts" / "deploy.ts"
        ts_file.parent.mkdir(parents=True, exist_ok=True)
        ts_file.write_text("await token.transfer(to, amount);\n")

        result = link_solidity_abi(
            tmp_path, [ts_func], [sol_func],
        )
        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.edge_type == "calls"
        assert (edge.meta or {}).get("call_kind") == "abi"
        assert edge.dst == sol_func.id
        assert edge.resolved_by == resolved_by.KEY_MATCH

    def test_viem_pattern_creates_edge(self, tmp_path: Path) -> None:
        """Creates abi_call edge from viem readContract to Solidity function."""
        from hypergumbo_core.linkers.solidity_abi import link_solidity_abi

        sol_func = _make_sol_sym("balanceOf")
        ts_func = _make_ts_sym("getBalance")

        ts_file = tmp_path / "scripts" / "getBalance.ts"
        ts_file.parent.mkdir(parents=True, exist_ok=True)
        ts_file.write_text(
            "const bal = await readContract({\n"
            "  functionName: 'balanceOf',\n"
            "  args: [addr],\n"
            "});\n"
        )

        result = link_solidity_abi(tmp_path, [ts_func], [sol_func])
        assert len(result.edges) == 1
        assert result.edges[0].dst == sol_func.id

    def test_no_edges_without_matching_names(self, tmp_path: Path) -> None:
        """No edges when TS methods don't match Solidity functions."""
        from hypergumbo_core.linkers.solidity_abi import link_solidity_abi

        sol_func = _make_sol_sym("transfer")
        ts_func = _make_ts_sym("deploy")

        ts_file = tmp_path / "scripts" / "deploy.ts"
        ts_file.parent.mkdir(parents=True, exist_ok=True)
        ts_file.write_text("await token.approve(spender, amount);\n")

        result = link_solidity_abi(tmp_path, [ts_func], [sol_func])
        assert len(result.edges) == 0

    def test_synthetic_node_created(self, tmp_path: Path) -> None:
        """Creates synthetic abi_call node for the call site."""
        from hypergumbo_core.linkers.solidity_abi import link_solidity_abi

        sol_func = _make_sol_sym("transfer")
        ts_func = _make_ts_sym("deploy")

        ts_file = tmp_path / "scripts" / "deploy.ts"
        ts_file.parent.mkdir(parents=True, exist_ok=True)
        ts_file.write_text("await token.transfer(to, amount);\n")

        result = link_solidity_abi(tmp_path, [ts_func], [sol_func])
        assert len(result.symbols) == 1
        syn = result.symbols[0]
        assert syn.kind == "call_site"
        assert syn.meta.get("call_kind") == "abi"
        assert "transfer" in syn.name

    def test_edge_confidence(self, tmp_path: Path) -> None:
        """Edge confidence is 0.75 (name-based matching is heuristic)."""
        from hypergumbo_core.linkers.solidity_abi import link_solidity_abi

        sol_func = _make_sol_sym("transfer")
        ts_func = _make_ts_sym("deploy")

        ts_file = tmp_path / "scripts" / "deploy.ts"
        ts_file.parent.mkdir(parents=True, exist_ok=True)
        ts_file.write_text("await token.transfer(to, amount);\n")

        result = link_solidity_abi(tmp_path, [ts_func], [sol_func])
        assert result.edges[0].confidence == 0.75

    def test_no_solidity_functions_early_return(self, tmp_path: Path) -> None:
        """Returns empty result when no Solidity functions exist."""
        from hypergumbo_core.linkers.solidity_abi import link_solidity_abi

        ts_func = _make_ts_sym("deploy")
        ts_file = tmp_path / "deploy.ts"
        ts_file.write_text("await token.transfer(to, amount);\n")

        result = link_solidity_abi(tmp_path, [ts_func], [])
        assert len(result.edges) == 0
        assert len(result.symbols) == 0
        assert result.run is not None


class TestRequirementChecks:
    """Tests for linker activation requirement functions."""

    def test_count_ts_js_files(self) -> None:
        """Counts unique TS/JS file paths."""
        from unittest.mock import MagicMock
        from hypergumbo_core.linkers.solidity_abi import _count_ts_js_files

        ctx = MagicMock()
        ctx.symbols = [
            _make_ts_sym("a", path="src/a.ts"),
            _make_ts_sym("b", path="src/a.ts"),  # same path
            _make_ts_sym("c", path="src/b.ts"),
            _make_sol_sym("d"),  # not JS/TS
        ]
        assert _count_ts_js_files(ctx) == 2

    def test_count_solidity_functions(self) -> None:
        """Counts Solidity function symbols."""
        from unittest.mock import MagicMock
        from hypergumbo_core.linkers.solidity_abi import _count_solidity_functions

        ctx = MagicMock()
        ctx.symbols = [
            _make_sol_sym("transfer"),
            _make_sol_sym("Token", kind="contract"),
            _make_sol_sym("approve"),
            _make_ts_sym("deploy"),
        ]
        assert _count_solidity_functions(ctx) == 2


class TestRegistryIntegration:
    """Tests for linker registration and dispatch."""

    def test_linker_registered(self) -> None:
        """solidity_abi linker is registered in the linker registry."""
        from hypergumbo_core.linkers.registry import list_registered

        # Ensure the module is imported (triggers @register_linker)
        import hypergumbo_core.linkers.solidity_abi

        assert "solidity-abi-linker" in list_registered()

    def test_linker_function_runs(self, tmp_path: Path) -> None:
        """The registered linker function produces results via LinkerContext."""
        from unittest.mock import MagicMock
        from hypergumbo_core.linkers.solidity_abi import solidity_abi_linker

        sol_func = _make_sol_sym("transfer")
        ts_func = _make_ts_sym("deploy", path="scripts/deploy.ts")

        ts_file = tmp_path / "scripts" / "deploy.ts"
        ts_file.parent.mkdir(parents=True, exist_ok=True)
        ts_file.write_text("await token.transfer(to, amount);\n")

        ctx = MagicMock()
        ctx.symbols = [sol_func, ts_func]
        ctx.repo_root = tmp_path

        result = solidity_abi_linker(ctx)
        assert len(result.edges) == 1
        assert result.edges[0].edge_type == "calls"
        assert (result.edges[0].meta or {}).get("call_kind") == "abi"


class TestTheSyntheticNodeCarriesTheHostFileLanguage:
    """WI-dovog. The synthetic call-site id's language slot, and the Symbol's
    ``discovery_language``, come from the HOST FILE (``js_ts_language_from_path``,
    the helper ADR-0031 Class B names and database_query / graphql_resolver /
    event_sourcing / ipc already use), not from the literal ``"typescript"``
    the linker was born with.

    WHY IT MATTERS BEYOND TIDINESS. verify-claims derives the languages that
    "made calls" from the src id's first segment, and its catalogue map from
    the NODES' languages. A literal ``typescript:`` on a call site found in a
    ``.js`` file -- openzeppelin-contracts, 6689 such edges, 0 typescript
    nodes -- put ``typescript`` in the former and nowhere in the latter, and
    every boundary and taint claim over the repository was withheld as
    "typescript made calls but has no I/O catalog". WI-mital's family.
    ``language`` itself stays ``None`` (Class B).
    """

    @pytest.mark.parametrize("filename,expected", [
        ("scripts/deploy.js", "javascript"),
        ("scripts/deploy.mjs", "javascript"),
        ("scripts/deploy.jsx", "javascript"),
        ("scripts/deploy.ts", "typescript"),
        ("scripts/deploy.tsx", "typescript"),
        # WI-komum: solidity_abi globs ``.mts`` (``_TS_JS_EXTENSIONS``); the
        # analyzer tags it ``typescript``, and the helper used to say javascript.
        ("scripts/deploy.mts", "typescript"),
    ])
    def test_id_slot_and_discovery_language_follow_the_file(
        self, tmp_path: Path, filename: str, expected: str,
    ) -> None:
        from hypergumbo_core.linkers.solidity_abi import link_solidity_abi

        sol_func = _make_sol_sym("transfer")
        ts_func = _make_ts_sym("deploy")
        src = tmp_path / filename
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_text("await token.transfer(to, amount);\n")

        result = link_solidity_abi(tmp_path, [ts_func], [sol_func])
        assert len(result.symbols) == 1 and len(result.edges) == 1
        syn = result.symbols[0]
        assert syn.id.split(":", 1)[0] == expected, syn.id
        assert syn.discovery_language == expected
        assert syn.language is None
        assert syn.protocol_origin == "solidity_abi"
        assert result.edges[0].src == syn.id
        assert result.edges[0].src.split(":", 1)[0] == expected


class TestCallSiteIdsNameTheirOwnKind:
    """ADR-0036 Ruling 2: the last slot of a node id IS ``Symbol.kind``. A
    call-site stand-in ended in ``abi_call`` on a ``kind="call_site"`` Symbol."""

    def _result(self, tmp_path: Path):
        from hypergumbo_core.linkers.solidity_abi import link_solidity_abi

        (tmp_path / "client.ts").write_text(
            "const tx = await token.transfer(to, 5);\n"
            "const bal = await token.balanceOf(to);\n"
        )
        sols = [_make_sol_sym("transfer"), _make_sol_sym("balanceOf", start_line=5)]
        return link_solidity_abi(tmp_path, [_make_ts_sym("pay", path="client.ts")], sols), sols

    def test_the_fixture_emits_two_call_sites(self, tmp_path: Path) -> None:
        result, _ = self._result(tmp_path)
        assert sorted(s.name for s in result.symbols) == ["abi_call:balanceOf", "abi_call:transfer"]

    def test_every_id_ends_in_its_symbols_kind(self, tmp_path: Path) -> None:
        result, _ = self._result(tmp_path)
        wrong = [(s.id, s.kind) for s in result.symbols if s.id.rsplit(":", 1)[1] != s.kind]
        assert wrong == []

    def test_every_edge_joins_a_call_site_to_a_function(self, tmp_path: Path) -> None:
        result, sols = self._result(tmp_path)
        ids = {s.id for s in result.symbols}
        targets = {s.id for s in sols}
        assert len(result.edges) == 2
        assert [(e.src, e.dst) for e in result.edges
                if e.src not in ids or e.dst not in targets] == []


class TestCallSiteIdsNameTheirOwnName:
    """ADR-0036 Ruling 1: a node id's name slot is the sanitized
    ``Symbol.name``. The stand-in's slot was ``<function>.<12 hex>``, a hash of
    ``(path, line, function)`` (all already in the id), while its name is
    ``abi_call:<function>``. The hash bought no distinctness: the scan keeps one
    call site per (file, function), so two calls on one line name two different
    functions and differ in the name slot anyway."""

    def _result(self, tmp_path: Path):
        from hypergumbo_core.linkers.solidity_abi import link_solidity_abi

        (tmp_path / "client.js").write_text(
            "await token.transfer(a, 1); const b = await token.balanceOf(a);\n"
            "await token.transfer(c, 2);\n"
        )
        sols = [_make_sol_sym("transfer"), _make_sol_sym("balanceOf", start_line=5)]
        return link_solidity_abi(tmp_path, [], sols)

    def test_the_fixture_emits_two_call_sites_on_one_line(self, tmp_path: Path) -> None:
        result = self._result(tmp_path)
        assert sorted((s.name, s.span.start_line) for s in result.symbols) == [
            ("abi_call:balanceOf", 1), ("abi_call:transfer", 1),
        ]

    def test_every_name_slot_is_the_sanitized_name(self, tmp_path: Path) -> None:
        from hypergumbo_core.ir import sanitize_id_name_segment

        result = self._result(tmp_path)
        assert result.symbols
        wrong = [
            (s.id, s.name) for s in result.symbols
            if s.id.rsplit(":", 2)[1] != sanitize_id_name_segment(s.name)
        ]
        assert wrong == []

    def test_same_line_call_sites_keep_distinct_ids(self, tmp_path: Path) -> None:
        result = self._result(tmp_path)
        ids = [s.id for s in result.symbols]
        assert len(ids) == 2 and len(set(ids)) == 2

    def test_the_edges_start_on_the_stand_ins(self, tmp_path: Path) -> None:
        """Control: the edges are re-keyed with the ids, none dangles."""
        result = self._result(tmp_path)
        ids = {s.id for s in result.symbols}
        assert len(result.edges) == 2
        assert {e.src for e in result.edges} == ids
