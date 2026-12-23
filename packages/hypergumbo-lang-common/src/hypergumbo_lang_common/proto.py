# SPDX-License-Identifier: AGPL-3.0-or-later
"""Protocol Buffers (Proto) analysis pass using tree-sitter.

This analyzer uses tree-sitter to parse .proto files and extract:
- Service declarations (gRPC services)
- RPC method declarations with request/response types
- Message declarations
- Enum declarations
- Import relationships
- Doc comments (populated onto extracted symbols via populate_docstrings_from_tree)

If tree-sitter with Proto support is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
1. Check if tree-sitter with Proto grammar is available
2. If not available, return skipped result (not an error)
3. Parse all .proto files and extract symbols
4. Detect import statements and create import edges: an import ends on the
   imported file's node when the tree holds it, looked up along the
   directories above the importing file (``search_path_candidates``: protoc's
   ``-I`` roots are not known, but the importing file is under one of them),
   else on the ``make_module_import_dst`` stand-in for the name as written
5. Create contains edges from services to their RPC methods
6. Populate doc comments onto extracted symbols by position lookup

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Uses tree-sitter-language-pack for Proto grammar
- Proto files define cross-language interfaces (gRPC)
- Complements the gRPC linker for full stack tracing

Proto-Specific Considerations
-----------------------------
- Proto files define the interface for gRPC services
- Services contain RPC methods with request/response message types
- Messages can be nested
- Imports reference other .proto files (including google/protobuf/)
- Package declarations scope the canonical names

Identity (WI-tusad)
-------------------
A message, enum or rpc is named bare (``Inner``, ``Get``) and qualified by the
package and EVERY enclosing message or service (``demo.A.B.Inner``,
``demo.S.Get``; the immediate parent alone used to stand in, so ``A.B.Inner``
and ``C.B.Inner`` shared ``demo.B.Inner``). Messages and rpc methods mint the
ADR-0035 producer stable_id over that chain with
``overload_arity.declared_arity_stable_id`` (no arity: protoc rejects two rpcs
or two messages of one name in one scope, so the chain alone is unique).
Before, neither computed a stable_id and rode the backstop floor key
(kind, file, bare name), which ``A.Inner`` / ``B.Inner`` and ``S.Get`` /
``T.Get`` share, so both members of each pair were null. Services and enums
keep the backstop's table formula.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.analyze.base import (
    file_outcome,
    files_in_workers,
    skipping_failed_file,
    claim_declaration_silence,
    AnalysisResult,
    TreeSitterAnalyzer,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_module_import_dst,
    make_symbol_id,
    node_text,
    populate_docstrings_from_tree,
    FileAnalysis,
)
from hypergumbo_core.analyze.edge_target import in_tree_file_id, search_path_candidates
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import new_execution_id
from hypergumbo_core.ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import declared_arity_stable_id
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("proto")

#: The kinds this analyzer mints a producer stable_id for (WI-tusad). The
#: others (``interface`` for a service, ``enum``) take the backstop's table
#: formula.
_PRODUCER_KINDS = frozenset({"message", "method"})


def find_proto_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Proto files in the repository."""
    yield from find_files(repo_root, ["*.proto"])


def _extract_rpc_signature(rpc_node: "tree_sitter.Node", source: bytes) -> str:
    """Extract RPC signature showing request/response types.

    Proto RPC syntax:
        rpc GetUser(GetUserRequest) returns (GetUserResponse);
        rpc ListUsers(ListUsersRequest) returns (stream User);

    Returns signature like "(GetUserRequest) returns (GetUserResponse)"
    or "(ListUsersRequest) returns (stream User)" for streaming.
    """
    request_type: Optional[str] = None
    response_type: Optional[str] = None
    request_stream = False
    response_stream = False

    # Parse the RPC node structure
    in_request = False
    in_response = False

    for child in rpc_node.children:
        if child.type == "(":
            if request_type is None:
                in_request = True
            else:
                in_response = True
        elif child.type == ")":
            in_request = False
            in_response = False
        elif child.type == "stream":
            if in_request:
                request_stream = True
            elif in_response or (request_type is not None and response_type is None):
                response_stream = True
        elif child.type == "message_or_enum_type":
            type_text = node_text(child, source).strip()
            if in_request:
                request_type = type_text
            elif in_response or (request_type is not None and response_type is None):
                response_type = type_text

    # Build signature
    req = f"stream {request_type}" if request_stream else request_type or ""
    resp = f"stream {response_type}" if response_stream else response_type or ""

    return f"({req}) returns ({resp})"


def _extract_package_name(root: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract package name from the proto file."""
    for child in root.children:
        if child.type == "package":
            full_ident = find_child_by_type(child, "full_ident")
            if full_ident:
                return node_text(full_ident, source).strip()
    return None


def _make_proto_symbol(
    file_path: str,
    run_id: str,
    package_name: Optional[str],
    node: "tree_sitter.Node",
    source: bytes,
    name: str,
    kind: str,
    prefix: Optional[str] = None,
    signature: Optional[str] = None,
    framework_role: Optional[str] = None,
) -> Symbol:
    """Create a Symbol from a tree-sitter node.

    When *framework_role* is set, the canonical construct kind is recorded in
    ``kind`` (e.g. ``interface``/``method``) and the framework-participation
    role in ``meta['framework_role']`` (WI-rilal / audit-0013 Cluster 27D
    fold: ``service`` -> ``interface``, ``rpc`` -> ``method``).
    """
    start_line = node.start_point[0] + 1
    end_line = node.end_point[0] + 1
    start_col = node.start_point[1]
    end_col = node.end_point[1]

    # Build qualified name with package prefix
    name_parts = []
    if package_name:
        name_parts.append(package_name)
    if prefix:
        name_parts.append(prefix)
    name_parts.append(name)
    qualified_name = ".".join(name_parts)

    span = Span(
        start_line=start_line,
        end_line=end_line,
        start_col=start_col,
        end_col=end_col,
    )
    sym_id = make_symbol_id("proto", file_path, start_line, end_line, name, kind)
    return Symbol(
        id=sym_id,
        stable_id=declared_arity_stable_id(
            kind=kind, lang="proto", path=file_path, name=name,
            qualified_name=qualified_name, arity=None,
        ) if kind in _PRODUCER_KINDS else None,
        name=name,
        qualified_name=qualified_name,
        kind=kind,
        language="proto",
        path=file_path,
        span=span,
        origin=PASS_ID,
        origin_run_id=run_id,
        signature=signature,
        meta={"framework_role": framework_role} if framework_role else None,
    )


def _scope_chain(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The enclosing messages and service of ``node``, outermost first, dotted.

    ``None`` at file level. Every level is kept: the immediate parent alone
    names ``A.B.Inner`` and ``C.B.Inner`` both ``B.Inner`` (WI-tusad).
    """
    parts: list[str] = []
    current = node.parent
    while current is not None:
        name_type = {"message": "message_name", "service": "service_name"}.get(current.type)
        if name_type is not None:
            name_node = find_child_by_type(current, name_type)
            if name_node is not None:
                parts.append(node_text(name_node, source).strip())
        current = current.parent
    return ".".join(reversed(parts)) or None


def _extract_symbols_and_edges(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
    abs_path: Path,
) -> tuple[list[Symbol], list[Edge]]:
    """Extract all symbols and edges from a parsed Proto file.

    ``file_path`` is the repository-relative path, ``abs_path`` the file on
    disk (the import lookup derives the repository root from the two).
    """
    # Every symbol goes through ``add_symbol``: two same-name declarations on
    # one line are two symbols with one location id, and the later takes its
    # ``@<column>`` (ADR-0036 Ruling 1) before an edge below copies its id.
    declared = FileAnalysis()
    symbols = declared.symbols
    edges: list[Edge] = []

    root = tree.root_node
    package_name = _extract_package_name(root, source)

    # Track service symbols for creating contains edges
    service_symbols: dict[str, Symbol] = {}

    for node in iter_tree(root):
        if node.type == "service":
            # Extract service name
            service_name_node = find_child_by_type(node, "service_name")
            if service_name_node:
                service_name = node_text(service_name_node, source).strip()
                service_sym = _make_proto_symbol(
                    file_path, run_id, package_name, node, source,
                    service_name, "interface", framework_role="service",
                )
                declared.add_symbol(service_sym)
                service_symbols[service_name] = service_sym

        elif node.type == "rpc":
            # Extract RPC - need to find parent service
            rpc_name_node = find_child_by_type(node, "rpc_name")
            if rpc_name_node:
                rpc_name = node_text(rpc_name_node, source).strip()
                rpc_sig = _extract_rpc_signature(node, source)

                # The parent service names the rpc (an rpc sits directly in
                # a service body, so the chain is the service).
                service_name = _scope_chain(node, source)

                rpc_sym = _make_proto_symbol(
                    file_path, run_id, package_name, node, source,
                    rpc_name, "method",
                    prefix=service_name,
                    signature=rpc_sig,
                    framework_role="rpc",
                )
                declared.add_symbol(rpc_sym)

                # Create contains edge from service to rpc.
                # _make_proto_symbol always builds a real Span.
                if service_name and service_name in service_symbols:
                    assert rpc_sym.span is not None  # for type checker
                    edges.append(Edge.create(
                        src=service_symbols[service_name].id,
                        dst=rpc_sym.id,
                        edge_type="contains",
                        evidence_type="enclosing_scope",
                        line=rpc_sym.span.start_line,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                    ))

        elif node.type == "message":
            # Extract message name
            message_name_node = find_child_by_type(node, "message_name")
            if message_name_node:
                message_name = node_text(message_name_node, source).strip()
                message_sym = _make_proto_symbol(
                    file_path, run_id, package_name, node, source,
                    message_name, "message", prefix=_scope_chain(node, source),
                )
                declared.add_symbol(message_sym)

        elif node.type == "enum":
            # Extract enum name
            enum_name_node = find_child_by_type(node, "enum_name")
            if enum_name_node:
                enum_name = node_text(enum_name_node, source).strip()
                enum_sym = _make_proto_symbol(
                    file_path, run_id, package_name, node, source,
                    enum_name, "enum", prefix=_scope_chain(node, source),
                )
                declared.add_symbol(enum_sym)

        elif node.type == "import":
            # Extract import path
            import_string = find_child_by_type(node, "string")
            if import_string:
                import_path = node_text(import_string, source).strip().strip('"')
                # protoc reads the name along its -I roots, each a directory
                # above this file: the imported file's node when the tree
                # holds it, else the stand-in for the name as written.
                found = in_tree_file_id(
                    abs_path, file_path, search_path_candidates(file_path, import_path),
                )
                edges.append(Edge.create(
                    src=make_file_id("proto", file_path),
                    dst=found or make_module_import_dst("proto", import_path),
                    edge_type="imports",
                    evidence_type="ast_import",
                    line=node.start_point[0] + 1,
                    is_resolved=found is not None,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                ))

    return symbols, edges


class ProtoAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based analyzer for Protocol Buffers files.

    Extracts services, RPC methods, messages, enums, and import edges.
    Uses language_pack_name for the proto grammar.
    """

    lang = "proto"
    file_patterns: ClassVar[list[str]] = ["**/*.proto"]
    language_pack_name = "proto"
    #: ``analyze`` shares its files among forked workers.
    own_loop_in_workers: ClassVar[bool] = True

    def analyze(self, repo_root: Path, max_files: int | None = None) -> AnalysisResult:
        """Run Proto analysis."""
        if not self._check_grammar_available():
            import warnings
            warnings.warn(
                f"{self.lang} analysis skipped: grammar not available. "
                f"Install the required tree-sitter grammar package.",
                UserWarning,
                stacklevel=2,
            )
            return AnalysisResult(
                skipped=True,
                skip_reason=f"{self.lang} tree-sitter grammar not available",
                skip_reason_code=DEPENDENCY_UNAVAILABLE,
            )

        parser = self._create_parser()
        run_id = new_execution_id()
        start_time = time.time()
        files_analyzed = 0

        all_symbols: list[Symbol] = []
        all_edges: list[Edge] = []

        # The run exists before the files are read, so a file whose reading
        # raises is recorded on it, skipped, and the others are read.
        run = AnalysisRun(
            execution_id=run_id,
            pass_id=PASS_ID,
            version=PASS_VERSION,
        )
        def read(file_path: Path) -> tuple[Optional[tuple[list[Symbol], list[Edge]]], bool]:
            """The file's symbols and edges (``None`` if it could not be read
            or its reading raised), and whether its reading raised."""
            try:
                source = file_path.read_bytes()
            except (OSError, IOError):  # pragma: no cover - defensive
                return None, False  # Skip files we can't read
            rel_path = str(file_path.relative_to(repo_root))
            found = None
            with skipping_failed_file(run, rel_path, "symbols") as failure:
                tree = parser.parse(source)
                symbols, edges = _extract_symbols_and_edges(
                    tree, source, rel_path, run_id, file_path,
                )
                populate_docstrings_from_tree(tree.root_node, source, symbols)
                found = symbols, edges
            return found, failure.failed

        # A file's reading sees only the file: forked workers may share the
        # files out (``files_in_workers``); the results are added in file order.
        files = list(find_proto_files(repo_root))
        outcomes = files_in_workers(files, read, run)
        for index, file_path in enumerate(files):
            found, failed = file_outcome(outcomes, index, file_path, read, run)
            if failed:
                run.files_skipped += 1
            elif found is not None:
                all_symbols.extend(found[0])
                all_edges.extend(found[1])
                files_analyzed += 1

        duration_ms = int((time.time() - start_time) * 1000)

        run.files_analyzed = files_analyzed
        run.duration_ms = duration_ms
        claim_declaration_silence(run, all_symbols, all_symbols, all_edges)

        return AnalysisResult(
            symbols=all_symbols,
            edges=all_edges,
            run=run,
        )


_analyzer = ProtoAnalyzer()


def is_proto_tree_sitter_available() -> bool:
    """Check if tree-sitter with Proto grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("proto")
def analyze_proto(repo_root: Path) -> AnalysisResult:
    """Analyze all Proto files in the repository.

    Args:
        repo_root: Path to the repository root.

    Returns:
        AnalysisResult with symbols and edges found.
    """
    return _analyzer.analyze(repo_root)
