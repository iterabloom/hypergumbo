# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bridge linker: Solidity ABI bridge for connecting TS/JS contract calls to Solidity functions.

This linker creates ``calls`` edges (tagged ``meta.call_kind="abi"``) between
TypeScript/JavaScript code that calls Solidity contract methods (via
ethers.js, viem, or similar libraries) and the corresponding Solidity function
definitions. (The bespoke ``abi_call`` edge type was folded onto the canonical
``calls`` per the audit-findings 0002 relationship-axis consolidation.)

How It Works
------------
A JavaScript call binds to a Solidity function only when its RECEIVER is known
to be an instance of a named contract, and that contract declares or inherits
the function (WI-kabin). A method name alone binds nothing: ``str.slice(1)`` is
``String.prototype.slice``, not ``Arrays.slice``, and ``Report.load(...)`` is a
JavaScript class's static, not ``Memory.load``. Binding by name alone produced
6,690 edges on openzeppelin-contracts, three of three sampled wrong.

1. **Solidity side** (:class:`_SolidityIndex`): every callable member
   (``SOLIDITY_CALLABLE_DECLARATION_KINDS``) is indexed by its declaring
   contract (the ``Contract.`` prefix of its name) and short name; the
   ``inherits`` edges between contracts give each contract its bases. A
   function a contract does not declare resolves to the declarations at the
   nearest inheritance depth that has any. A free function (no contract
   prefix) is never a contract-instance call.

2. **TS/JS side** (:func:`_scan_contract_calls`): each JS/TS file is read
   twice. The first pass collects what each receiver NAME was bound to, by
   one of the shapes that name a contract:

   - ``x = await ethers.deployContract('Name')`` (also ``getContractAt`` and
     hardhat-deploy's ``getContract``);
   - ``F = await ethers.getContractFactory('Name')`` then ``x = await
     F.deploy(...)``;
   - TypeChain's ``x = Name__factory.connect(...)`` / ``new Name__factory(...)``;
   - ``x = new ethers.Contract(addr, NameAbi, ...)``, where the ABI expression
     names a contract (``Name.abi``, ``NameAbi``, ``NAME_ABI``, matched
     case-insensitively against the contract names).

   ``this.x = ...`` binds ``x``, so a fixture's ``const mock = ...`` and a
   test's ``this.mock.f()`` meet. A hardhat-exposed name (``'$Name'``) binds
   ``Name``, and its ``$f`` methods are ``f``. The second pass keeps each
   ``receiver.f(`` (also ``receiver.connect(signer).f(``) whose receiver is
   bound, and each viem ``functionName: 'f'`` whose object literal (six lines
   either side) carries an ``abi:`` naming a contract.

3. A call site binds when its receiver's contracts resolve ``f`` to exactly
   ONE Solidity function. Several (the receiver name bound to two contracts
   in the file, two same-named contracts, a diamond) leave the call alone:
   a guess among them is the error this linker exists not to make.

The first call site per (file, function, receiver contracts) gets a synthetic
``call_site`` node and one edge to its target, confidence 0.75, marked
``key_match``: the contract name is a key both sides declare (the deployed
name in JavaScript, the contract in Solidity).

Why This Design
---------------
- Solidity contract ABIs are a stable function interface, and JS/TS reaches
  them through a contract object whose contract is named where it is made.
  The name at the call alone is not evidence: every common method name
  (``push``, ``length``, ``slice``, ``load``) is also a Solidity function in
  any sizeable codebase.
- Source scanning is used rather than ABI artifact parsing to avoid dependency
  on build output. This works even when the project hasn't been compiled.
- Not covered: a receiver bound in another file (a shared fixture module), a
  contract name held in a variable (``deployContract(Token, ...)``), viem
  calls whose ``abi`` is not named after a contract. Those calls get no edge.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from .. import resolved_by
from ..analyze.base import make_symbol_id
from ..symbol_kinds import SOLIDITY_CALLABLE_DECLARATION_KINDS, container_kind_names
from ._text_filters import js_ts_language_from_path, read_source_text
from ..ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, make_pass_id
from ..taxonomy import JS_TS_LANGUAGES, extension_suffixes
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerRequirement,
    LinkerResult,
    register_linker,
)
from ..pass_silence import silence_reason_for_candidates
from ..type_backends import producers_of

PASS_ID = make_pass_id("solidity-abi-linker")

_IDENT = r"[A-Za-z_$][\w$]*"

# A contract-instance method call: ``recv.f(`` or ``recv.connect(signer).f(``,
# with ``recv`` an identifier or ``this.identifier``.
_METHOD_CALL = re.compile(
    rf"""(?<![\w$.])(?:this\s*\.\s*)?({_IDENT})"""
    rf"""(?:\s*\.\s*connect\s*\([^()]*\))?\s*\.\s*({_IDENT})\s*\(""",
)

# viem config: functionName: 'f' and the ABI the object literal names.
_VIEM_FUNCTION_NAME = re.compile(r"""functionName\s*:\s*['"]([\w$]+)['"]""")
_VIEM_ABI = re.compile(r"""\babi\s*:\s*([\w$.]+)""")

# Receiver bindings. ``x`` / ``this.x`` on the left; the right names a contract.
_LHS = rf"""(?:this\s*\.\s*)?({_IDENT})\s*=\s*(?:await\s+)?"""
_BIND_DEPLOY = re.compile(
    _LHS + r"""ethers\s*\.\s*(?:deployContract|getContractAt|getContract)"""
    r"""\s*\(\s*['"]([\w$]+)['"]""",
)
_BIND_FACTORY = re.compile(
    _LHS + r"""ethers\s*\.\s*getContractFactory\s*\(\s*['"]([\w$]+)['"]""",
)
_BIND_FACTORY_DEPLOY = re.compile(_LHS + rf"""({_IDENT})\s*\.\s*deploy\s*\(""")
_BIND_TYPECHAIN = re.compile(
    _LHS + r"""(?:new\s+)?([\w$]+)__factory\b""",
)
_BIND_NEW_CONTRACT = re.compile(
    _LHS + r"""new\s+(?:ethers\s*\.\s*)?Contract\s*\(\s*[^,()]+,\s*([\w$.]+)""",
)

# How far (in lines) a viem functionName looks for its object's ``abi:``.
_VIEM_WINDOW = 6

# File extensions to scan for contract calls: the shared JS/TS list (WI-hizon;
# the private copy here lacked ``.cjs`` / ``.cts``).
_TS_JS_EXTENSIONS = extension_suffixes(*JS_TS_LANGUAGES)


def _collect_solidity_functions(
    symbols: list[Symbol],
) -> dict[str, list[Symbol]]:
    """Build a map of Solidity function names to their Symbol objects.

    Only includes ``function`` and ``constructor`` kinds. Events, modifiers,
    contracts, interfaces, and libraries are excluded since they're not
    callable through the ABI from TS/JS. A qualified name
    (``Contract.function``) is also indexed by its short name.
    """
    result: dict[str, list[Symbol]] = defaultdict(list)
    for sym in symbols:
        if sym.language != "solidity":
            continue
        if sym.kind not in SOLIDITY_CALLABLE_DECLARATION_KINDS:
            continue
        result[sym.name].append(sym)
        if "." in sym.name:
            short_name = sym.name.rsplit(".", 1)[-1]
            if short_name not in result or sym not in result[short_name]:
                result[short_name].append(sym)
    return dict(result)


def _strip_exposed(name: str) -> str:
    """hardhat-exposed's ``$Name`` contract and ``$f`` method are ``Name``/``f``."""
    return name[1:] if name.startswith("$") else name


class _SolidityIndex:
    """Contracts, their bases, and the functions each declares."""

    def __init__(self, symbols: list[Symbol], edges: list[Edge]) -> None:
        containers = container_kind_names()
        self.contract_ids: dict[str, set[str]] = defaultdict(set)
        names: dict[str, str] = {}
        for sym in symbols:
            if sym.language == "solidity" and sym.kind in containers:
                self.contract_ids[sym.name].add(sym.id)
                names[sym.id] = sym.name
        self._name_of = names
        self._bases: dict[str, list[str]] = defaultdict(list)
        for edge in edges:
            if (edge.edge_type == "inherits" and edge.src in names
                    and edge.dst in names):
                self._bases[edge.src].append(edge.dst)
        self.declared: dict[tuple[str, str], list[Symbol]] = defaultdict(list)
        for sym in symbols:
            if (sym.language == "solidity" and "." in sym.name
                    and sym.kind in SOLIDITY_CALLABLE_DECLARATION_KINDS):
                owner, short = sym.name.rsplit(".", 1)
                self.declared[(owner, short)].append(sym)
        self.function_names = {short for _owner, short in self.declared}
        self._lower = {name.lower(): name for name in self.contract_ids}

    def contract_named(self, text: str) -> str | None:
        """The contract an ABI expression names (``Name.abi``, ``NameAbi``)."""
        base = text.split(".")[0]
        for suffix in ("_abi", "abi"):
            if base.lower().endswith(suffix) and len(base) > len(suffix):
                base = base[: -len(suffix)]
                break
        return self._lower.get(base.lower())

    def resolve(self, contract: str, function: str) -> list[Symbol]:
        """The declarations of ``function`` a ``contract`` instance runs.

        Its own, else those at the nearest inheritance depth that has any.
        """
        level = set(self.contract_ids.get(contract, ()))
        seen = set(level)
        while level:
            found = [
                sym
                for cid in sorted(level)
                for sym in self.declared.get((self._name_of[cid], function), [])
            ]
            if found:
                return found
            level = {
                base for cid in level for base in self._bases.get(cid, [])
                if base not in seen
            }
            seen |= level
        return []


def _receiver_bindings(lines: list[str], index: _SolidityIndex) -> dict[str, set[str]]:
    """Receiver name -> the contract names it is bound to in this file."""
    bound: dict[str, set[str]] = defaultdict(set)
    factories: dict[str, set[str]] = defaultdict(set)
    for line in lines:
        for m in _BIND_DEPLOY.finditer(line):
            bound[m.group(1)].add(_strip_exposed(m.group(2)))
        for m in _BIND_FACTORY.finditer(line):
            factories[m.group(1)].add(_strip_exposed(m.group(2)))
        for m in _BIND_TYPECHAIN.finditer(line):
            bound[m.group(1)].add(_strip_exposed(m.group(2)))
        for m in _BIND_NEW_CONTRACT.finditer(line):
            contract = index.contract_named(m.group(2))
            if contract is not None:
                bound[m.group(1)].add(contract)
    for line in lines:
        for m in _BIND_FACTORY_DEPLOY.finditer(line):
            if m.group(2) in factories:
                bound[m.group(1)] |= factories[m.group(2)]
    return bound


def _viem_contract(lines: list[str], at: int, index: _SolidityIndex) -> str | None:
    """The contract the ``abi:`` nearest to line ``at`` (0-based) names."""
    for distance in range(_VIEM_WINDOW + 1):
        for i in (at - distance, at + distance):
            if 0 <= i < len(lines):
                m = _VIEM_ABI.search(lines[i])
                if m is not None:
                    return index.contract_named(m.group(1))
    return None


def _scan_contract_calls(
    repo_root: Path,
    index: _SolidityIndex,
) -> list[tuple[str, str, int, frozenset[str]]]:
    """Scan TS/JS files for calls on receivers bound to a named contract.

    Returns ``(relative_path, function_name, line_number, contract_names)``
    tuples, the first per (file, function, contracts). ``function_name`` is
    a short Solidity function name the index knows.
    """
    results: list[tuple[str, str, int, frozenset[str]]] = []
    seen: set[tuple[str, str, frozenset[str]]] = set()

    from hypergumbo_core.discovery import get_file_index
    file_index = get_file_index()
    if file_index is not None and file_index.repo_root == repo_root:  # pragma: no cover - only via run_behavior_map
        ts_js_files = list(file_index.by_extension(*_TS_JS_EXTENSIONS))
    else:
        ts_js_files = [
            f for f in repo_root.rglob("*")
            if f.is_file() and f.suffix in _TS_JS_EXTENSIONS
        ]

    def keep(rel_path: str, name: str, line_num: int, contracts: frozenset[str]) -> None:
        if name not in index.function_names or not contracts:
            return
        key = (rel_path, name, contracts)
        if key not in seen:
            seen.add(key)
            results.append((rel_path, name, line_num, contracts))

    for ts_file in ts_js_files:
        try:
            rel_path = str(ts_file.relative_to(repo_root))
        except ValueError:  # pragma: no cover
            continue
        try:
            content = read_source_text(ts_file, errors="replace")
        except OSError:  # pragma: no cover
            continue

        lines = content.splitlines()
        bindings = _receiver_bindings(lines, index)
        for i, line in enumerate(lines):
            if bindings:
                for m in _METHOD_CALL.finditer(line):
                    receiver = bindings.get(m.group(1))
                    if receiver:
                        keep(rel_path, _strip_exposed(m.group(2)), i + 1,
                             frozenset(receiver))
            for m in _VIEM_FUNCTION_NAME.finditer(line):
                contract = _viem_contract(lines, i, index)
                if contract is not None:
                    keep(rel_path, m.group(1), i + 1, frozenset({contract}))

    return results


@dataclass
class SolidityAbiLinkResult:
    """Result of Solidity ABI bridge linking."""

    edges: list[Edge] = field(default_factory=list)
    symbols: list[Symbol] = field(default_factory=list)
    run: AnalysisRun | None = None


def link_solidity_abi(
    repo_root: Path,
    ts_js_symbols: list[Symbol],
    sol_symbols: list[Symbol],
    sol_edges: list[Edge] | None = None,
) -> SolidityAbiLinkResult:
    """Link TypeScript/JavaScript contract calls to Solidity function definitions.

    Creates ``calls`` edges (tagged ``meta.call_kind="abi"``) from synthetic
    TS/JS call-site nodes to Solidity function symbols, for calls whose
    receiver is bound to a named contract that declares or inherits the
    function (see the module docstring). A synthetic ``call_site`` node
    anchors each edge's source.

    Args:
        repo_root: Path to the repository root.
        ts_js_symbols: Unused; call sites come from scanning every JS/TS
            file in the repo file index (an rglob when no index is set).
        sol_symbols: All Solidity symbols.
        sol_edges: The graph's edges; its ``inherits`` edges between
            Solidity contracts give each contract its bases.

    Returns:
        SolidityAbiLinkResult with edges, symbols, and run metadata.
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    sol_functions = _collect_solidity_functions(sol_symbols)
    if not sol_functions:
        run.duration_ms = int((time.time() - start_time) * 1000)
        run.silence_reason = silence_reason_for_candidates(sol_functions)
        return SolidityAbiLinkResult(edges=[], symbols=[], run=run)

    index = _SolidityIndex(sol_symbols, sol_edges or [])
    call_sites = _scan_contract_calls(repo_root, index)

    result_edges: list[Edge] = []
    result_symbols: list[Symbol] = []
    minted: set[str] = set()

    for rel_path, func_name, line_num, contracts in call_sites:
        targets = {
            sym.id: sym
            for contract in sorted(contracts)
            for sym in index.resolve(contract, func_name)
        }
        if len(targets) != 1:
            # No declaring contract, or several: a guess is the error.
            continue
        (target,) = targets.values()

        # Create synthetic call-site node. WI-dovog: the id's language slot and
        # discovery_language come from the HOST FILE, the way ADR-0031 Class B
        # prescribes and database_query / graphql_resolver / event_sourcing /
        # ipc already do. The literal "typescript" this carried put
        # `typescript` into verify-claims' languages-with-calls for every .js
        # call site with no typescript node behind it, and every claim over
        # openzeppelin-contracts was withheld as "typescript has no I/O
        # catalog" (WI-mital's family).
        host_language = js_ts_language_from_path(Path(rel_path))
        syn_name = f"abi_call:{func_name}"
        # ADR-0036 Ruling 1: the name slot is the sanitized name
        # (``abi_call.transfer``). Ruling 2: the kind slot is the Symbol's
        # kind, not the folded word ``abi_call`` (which lives on in
        # meta["call_kind"]).
        syn_id = make_symbol_id(
            host_language, rel_path, line_num, line_num, syn_name, "call_site",
        )

        if syn_id not in minted:
            minted.add(syn_id)
            # ADR-0031 Class B: synthetic stand-in for a Solidity ABI call
            # site discovered in a JS/TS file.
            result_symbols.append(Symbol(
                id=syn_id,
                name=syn_name,
                kind="call_site",
                language=None,
                discovery_language=host_language,
                protocol_origin="solidity_abi",
                path=rel_path,
                span=Span(
                    start_line=line_num,
                    end_line=line_num,
                    start_col=0,
                    end_col=0,
                ),
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                meta={"call_kind": "abi"},
            ))

        result_edges.append(Edge.create(
            src=syn_id,
            dst=target.id,
            edge_type="calls",
            line=line_num,
            confidence=0.75,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type="ast_call_direct",
            meta={"detection_pattern": "abi_name_match", "call_kind": "abi"},
            # derived-from endpoints: the call-site node is minted here; the
            #   function is joined through the receiver's contract name
            derived_from=[target.id],
            resolved_by=resolved_by.KEY_MATCH,
        ))

    run.silence_reason = silence_reason_for_candidates(call_sites)
    run.duration_ms = int((time.time() - start_time) * 1000)

    return SolidityAbiLinkResult(
        edges=result_edges, symbols=result_symbols, run=run,
    )


def _count_ts_js_files(ctx: LinkerContext) -> int:
    """Count TypeScript/JavaScript files."""
    seen: set[str] = set()
    for sym in ctx.symbols:
        if sym.language in ("javascript", "typescript"):
            if sym.path not in seen:
                seen.add(sym.path)
    return len(seen)


def _count_solidity_functions(ctx: LinkerContext) -> int:
    """Count Solidity function symbols."""
    return sum(
        1 for sym in ctx.symbols
        if sym.language == "solidity"
        and sym.kind in SOLIDITY_CALLABLE_DECLARATION_KINDS
    )


SOLIDITY_ABI_REQUIREMENTS = [
    LinkerRequirement(
        name="ts_js_files",
        description="TypeScript/JavaScript files (contract callers)",
        check=_count_ts_js_files,
        languages=("javascript", "typescript"),
    ),
    LinkerRequirement(
        name="solidity_functions",
        description="Solidity function definitions (ABI targets)",
        check=_count_solidity_functions,
        languages=("solidity",),
    ),
]


@register_linker(
    "solidity-abi-linker",
    priority=14,
    description=(
        "Solidity ABI bridge - links TypeScript/JavaScript ethers.js and "
        "viem contract calls to Solidity function definitions"
    ),
    requirements=SOLIDITY_ABI_REQUIREMENTS,
    activation=LinkerActivation(
        language_pairs=[
            ("typescript", "solidity"),
            ("javascript", "solidity"),
        ],
    ),
    # CNF: javascript (JS/TS share the analyzer pass id) AND solidity (the
    # on-chain contract side) — both required for ABI binding resolution.
    depends_on=[producers_of("javascript"), ["solidity"]],
)
def solidity_abi_linker(ctx: LinkerContext) -> LinkerResult:
    """Solidity ABI linker for registry-based dispatch.

    Wraps link_solidity_abi() to use the LinkerContext/LinkerResult interface.
    """
    ts_js_symbols = [
        s for s in ctx.symbols if s.language in ("javascript", "typescript")
    ]
    sol_symbols = [s for s in ctx.symbols if s.language == "solidity"]

    result = link_solidity_abi(
        ctx.repo_root, ts_js_symbols, sol_symbols, sol_edges=ctx.edges,
    )

    return LinkerResult(
        symbols=result.symbols,
        edges=result.edges,
        run=result.run,
    )
