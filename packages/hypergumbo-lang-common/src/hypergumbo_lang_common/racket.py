# SPDX-License-Identifier: AGPL-3.0-or-later
"""Racket language analyzer using tree-sitter.

This module provides static analysis for Racket source code, extracting symbols
(functions, variables, structs) and edges (calls).

Symbols carry docstrings (extracted from the tree); functions also carry
cyclomatic complexity and line span. Call confidence is derived from the
evidence (ADR-0039): a call that resolves to a known symbol takes the
``ast_call_direct`` base; one that does not is still emitted as unresolved
(ADR-0037), pointed at an ``edge_target.external_target`` stand-in, so an
unresolved call is visible rather than absent.

A call is resolved by the shared ``NameResolver.lookup`` over a
``HolderRegistry`` of every definition by name, with the caller's file
(ADR-0064): the one definition of the name (``resolved_by`` name), else the
one in the caller's own file (``same_file``). A name several other files
define is a tie the lookup refuses, and the call is unresolved, as a name
nothing defines is; ``require`` forms are not read as evidence.

Racket is a general-purpose programming language in the Lisp/Scheme family,
known for its language-oriented programming features. It's widely used in
programming language research and computer science education.

Implementation approach:
- Uses tree-sitter-language-pack for Racket grammar
- Two-pass analysis: First pass collects all symbols, second pass extracts edges
- Handles Racket-specific constructs like define and struct.
  ``module+`` / ``module*`` are NOT extracted — they sit in the call-edge
  skip set and produce no symbol.

Key constructs extracted:
- (define (name args) body) - function definitions, each with a ``shape_id``
  hashed from the whole form, body included (spec §6 ``shape_id``). The
  grammar gives a form as a list of symbols, so the shape keeps the text of
  the control-flow forms (:data:`_RACKET_SHAPE_KEYWORDS`): ``(if c a b)`` and
  ``(max c a b)`` are two skeletons. The extractor runs its own
  loop, so it calls the shared shape step (``stamp_shape_ids``) once per
  file. A struct gets none: it is a name and field names, no body, and every
  struct of N fields would share one skeleton ("no body, no shape").
- (define name value) - variable definitions
- (struct name (fields)) - struct definitions, emitted as ``kind="class"``
- (name args) - function calls

Identity (WI-tusad scheme bump): every definition hashed only its name, so
``run`` in ``(module+ a ...)`` and ``run`` in ``(module+ b ...)`` tied, the
per-file split pass numbered them by emission, and deleting the first
renumbered the second; and ``compute_stable_id`` finds no parameter-list node
in a ``define`` form, so no function hashed its arity. Definitions now mint
``overload_arity.declared_arity_stable_id`` with the enclosing ``module`` /
``module+`` / ``module*`` names as their scope chain (``scheme.form_scope``),
and a function writes its lambda list to ``meta["parameters"]``
(``scheme.lambda_list_entries``: ``[y 1]`` has a default, the parameter after
``.`` is variadic, keyword parameters are by name and not counted;
``meta["param_count"]`` counts the same entries and the signature spells the
lambda list as written, ``scheme.lambda_list_signature``). A
top-level definition has no scope, so a zero-parameter top-level function,
variable or struct keeps its value. The submodule forms still produce no symbol
of their own.
"""

import time
from pathlib import Path
from typing import Any, Iterator, Optional, ClassVar, TYPE_CHECKING

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import new_execution_id
from hypergumbo_core.ir import AnalysisRun, Edge, NodeId, PASS_VERSION, Span, StableId, Symbol, _get_python_toolchain, make_pass_id
from hypergumbo_core.analyze.base import (
    skipping_failed_file,
    file_outcome,
    files_in_workers,
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    make_symbol_id,
    populate_docstrings_from_tree,
    SymbolsAt,
    stamp_shape_ids,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.edge_target import external_target
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.analyze.base import node_own_text as _get_node_text
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY,
    DeclaredArity,
    declared_arity,
    declared_arity_stable_id,
    nested_qualified_name,
)
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE
from hypergumbo_core.symbol_resolution import HolderRegistry, NameResolver
from hypergumbo_lang_common.scheme import (
    SCHEME_SHAPE_KEYWORD_HEADS, SCHEME_SHAPE_KEYWORDS, form_scope,
    lambda_list_entries, lambda_list_signature,
)

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("racket")

#: The words whose text a function's ``shape_id`` keeps
#: (``FileAnalysis.shape_keywords``): Scheme's control-flow forms
#: (``scheme.SCHEME_SHAPE_KEYWORDS``, which Racket's ``racket/base`` keeps),
#: plus Racket's own from the Racket Reference: ``begin0``, ``λ``, the
#: iteration forms of section 3.18 (``for`` and its ``for/…``, ``for*/…``
#: accumulating variants), ``match`` / ``match*`` (racket/match),
#: and ``with-handlers``. Ordinary procedure names are never listed (``raise``
#: is a procedure, as ``error`` is). The words count where Scheme's do
#: (``scheme.SCHEME_SHAPE_KEYWORD_HEADS``: a list's operator).
_RACKET_SHAPE_KEYWORDS: frozenset[str] = SCHEME_SHAPE_KEYWORDS | frozenset({
    "begin0", "λ", "match", "match*", "match-define", "with-handlers",
    "for", "for/list", "for/vector", "for/hash", "for/and", "for/or",
    "for/sum", "for/product", "for/first", "for/last", "for/fold",
    "for*", "for*/list", "for*/vector", "for*/hash", "for*/and", "for*/or",
    "for*/sum", "for*/product", "for*/first", "for*/last", "for*/fold",
})



def find_racket_files(root: Path) -> Iterator[Path]:
    """Find all Racket files in the given directory."""
    for ext in ("*.rkt", "*.rktl", "*.rktd"):
        for path in find_files(root, [ext]):
            if path.is_file():
                yield path



def _is_define_form(node: "tree_sitter.Node") -> bool:
    """Check if a list node is a define form."""
    if node.type != "list":
        return False
    children = [c for c in node.children if c.type not in ("(", ")")]
    if len(children) < 2:
        return False  # pragma: no cover
    return children[0].type == "symbol" and _get_node_text(children[0]) == "define"


def _is_function_define(node: "tree_sitter.Node") -> bool:
    """Check if a define form defines a function (define (name args) body)."""
    children = [c for c in node.children if c.type not in ("(", ")")]
    if len(children) < 2:
        return False  # pragma: no cover
    # Second element should be a list (the function signature)
    return children[1].type == "list"


def _is_struct_form(node: "tree_sitter.Node") -> bool:
    """Check if a list node is a struct form."""
    if node.type != "list":
        return False
    children = [c for c in node.children if c.type not in ("(", ")")]
    if len(children) < 2:
        return False  # pragma: no cover
    return children[0].type == "symbol" and _get_node_text(children[0]) == "struct"


def _get_function_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the function name from a function define form."""
    children = [c for c in node.children if c.type not in ("(", ")")]
    if len(children) < 2:
        return None  # pragma: no cover
    sig_list = children[1]
    sig_children = [c for c in sig_list.children if c.type not in ("(", ")")]
    if sig_children and sig_children[0].type == "symbol":
        return _get_node_text(sig_children[0])
    return None  # pragma: no cover


def _lambda_list(node: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """What follows the name in ``(define (name ...) ...)``."""
    children = [c for c in node.children if c.type not in ("(", ")")]
    return [c for c in children[1].children if c.type not in ("(", ")")][1:]


#: Forms whose body is a (sub)module: a definition inside one is scoped by it.
_MODULE_FORMS = frozenset({"module", "module+", "module*"})


def _racket_stable_id(
    node: "tree_sitter.Node", kind: str, name: str, rel_path: str,
    arity: Optional[DeclaredArity] = None,
) -> StableId:
    """The ADR-0035 producer id of a Racket definition: its enclosing
    ``module`` / ``module+`` / ``module*`` names as the scope chain, a
    function's lambda list as its arity (see the module docstring)."""
    return declared_arity_stable_id(
        kind=kind, lang="racket", path=rel_path, name=name,
        qualified_name=nested_qualified_name(form_scope(node, _MODULE_FORMS), name),
        arity=arity,
    )


def _get_variable_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the variable name from a variable define form."""
    children = [c for c in node.children if c.type not in ("(", ")")]
    if len(children) < 2:
        return None  # pragma: no cover
    if children[1].type == "symbol":
        return _get_node_text(children[1])
    return None  # pragma: no cover


def _get_struct_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the struct name from a struct form."""
    children = [c for c in node.children if c.type not in ("(", ")")]
    if len(children) < 2:
        return None  # pragma: no cover
    if children[1].type == "symbol":
        return _get_node_text(children[1])
    return None  # pragma: no cover


def _get_struct_fields(node: "tree_sitter.Node") -> list[str]:
    """Get field names from a struct form."""
    fields: list[str] = []
    children = [c for c in node.children if c.type not in ("(", ")")]
    if len(children) < 3:
        return fields  # pragma: no cover
    if children[2].type == "list":
        for child in children[2].children:
            if child.type == "symbol":
                fields.append(_get_node_text(child))
    return fields


def _get_call_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the function name from a call expression."""
    children = [c for c in node.children if c.type not in ("(", ")")]
    if children and children[0].type == "symbol":
        return _get_node_text(children[0])
    return None  # pragma: no cover


class _RacketExtractor:
    """Extraction logic for Racket source files."""

    def __init__(self, repo_root: Path, ts_analyzer: "RacketAnalyzer"):
        self.repo_root = repo_root
        self._ts_analyzer = ts_analyzer
        self.symbols: list[Symbol] = []
        # The file pass 1 is reading: its symbols, and what each function's
        # ``shape_id`` is hashed from (moved into ``symbols`` per file).
        self._file = FileAnalysis(
            shape_keywords=_RACKET_SHAPE_KEYWORDS,
            shape_keyword_heads=SCHEME_SHAPE_KEYWORD_HEADS,
        )
        self.edges: list[Edge] = []
        # Every definition of each name: a name two files define is a tie
        # the lookup sees, not the one collected last (ADR-0064).
        self._symbol_registry: dict[str, Symbol] = HolderRegistry()
        self._resolver = NameResolver(self._symbol_registry)
        self._run_id: str = ""
        # The current file's path as its symbols carry it (pass 2): the
        # caller's own file for the lookup.
        self._rel_path: str = ""
        # The current file's symbols by declaration position (pass 2).
        self._functions_at: SymbolsAt = {}

    def analyze(self) -> AnalysisResult:
        """Analyze all Racket files in the repository."""
        if not is_racket_tree_sitter_available():  # pragma: no cover
            # Defense-in-depth: RacketAnalyzer.analyze() gates on
            # _check_grammar_available() before constructing this extractor,
            # so this branch is unreachable through the public API.
            import warnings
            warnings.warn(
                "Racket analysis skipped: tree-sitter-language-pack not available",
                UserWarning,
                stacklevel=2,
            )
            return AnalysisResult(
                skipped=True,
                skip_reason="tree-sitter-language-pack not available",
                skip_reason_code=DEPENDENCY_UNAVAILABLE,
            )

        from tree_sitter_language_pack import get_parser

        start_time = time.time()
        self._run_id = new_execution_id()

        parser = get_parser("racket")
        racket_files = list(find_racket_files(self.repo_root))

        if not racket_files:
            return AnalysisResult()

        # The run exists before the files are read, so a file whose reading
        # raises is recorded on it (``skipping_failed_file``).
        run = AnalysisRun(
            execution_id=self._run_id,
            run_signature="",
            pass_id=PASS_ID,
            version=PASS_VERSION,
            toolchain=_get_python_toolchain(),
        )
        # Pass 1: Collect all symbols. One FileAnalysis per file: its
        # ``add_symbol`` gives a second same-name declaration on one line its
        # ``@<column>`` (ADR-0036 Ruling 1) before the edge pass reads an id
        # off a symbol, and the shared shape step hashes what it was handed.
        # Each file's symbols read only the file, so forked workers may share
        # the files out (``files_in_workers``); they are added in file order.
        def symbols_of(path: Path) -> list[Symbol]:
            self._file = FileAnalysis(
                shape_keywords=_RACKET_SHAPE_KEYWORDS,
                shape_keyword_heads=SCHEME_SHAPE_KEYWORD_HEADS,
            )
            with skipping_failed_file(run, str(path.relative_to(self.repo_root)), "symbols"):
                content = path.read_bytes()
                tree = parser.parse(content)
                self._extract_symbols(tree.root_node, path)
                stamp_shape_ids(self._file)
                populate_docstrings_from_tree(tree.root_node, content, self._file.symbols)
            # A file whose walk raised part-way keeps the symbols made before
            # the error.
            return self._file.symbols

        symbol_outcomes = files_in_workers(racket_files, symbols_of, run)
        for index, path in enumerate(racket_files):
            self.symbols.extend(file_outcome(symbol_outcomes, index, path, symbols_of, run))

        # Build symbol registry
        for sym in self.symbols:
            self._symbol_registry[sym.name] = sym
        # Each file's symbols, in the order of ``symbols``: what
        # ``symbols_at(self.symbols, rel_path)`` reads, gathered in one sweep.
        symbols_by_path: dict[str, list[Symbol]] = {}
        for sym in self.symbols:
            symbols_by_path.setdefault(sym.path, []).append(sym)

        # Pass 2: Extract edges. Each file's edges read the file and the
        # tables Pass 1 built and change nothing else, so forked workers may
        # share the files out: a file starts from empty ``edges`` and returns
        # them (those made before an error included), added in file order.
        def edges_of(path: Path) -> list[Edge]:
            self.edges = []
            with skipping_failed_file(run, str(path.relative_to(self.repo_root)), "edges"):
                content = path.read_bytes()
                tree = parser.parse(content)
                self._rel_path = str(path.relative_to(self.repo_root))
                self._functions_at = symbols_at(symbols_by_path.get(self._rel_path, []))
                self._extract_edges(tree.root_node, path)
            return self.edges

        edges: list[Edge] = []
        edge_outcomes = files_in_workers(racket_files, edges_of, run)
        for index, path in enumerate(racket_files):
            edges.extend(file_outcome(edge_outcomes, index, path, edges_of, run))
        self.edges = edges

        elapsed = time.time() - start_time

        run.duration_ms = int(elapsed * 1000)

        return AnalysisResult(
            symbols=self.symbols,
            edges=self.edges,
            run=run,
        )

    def _extract_symbols(self, node: "tree_sitter.Node", path: Path) -> None:
        """Extract symbols from a syntax tree node."""
        if _is_define_form(node):
            if _is_function_define(node):
                name = _get_function_name(node)
                if name:
                    lambda_list = _lambda_list(node)
                    signature = lambda_list_signature(name, lambda_list)
                    rel_path = str(path.relative_to(self.repo_root))
                    entries = lambda_list_entries(lambda_list)
                    meta: dict[str, Any] = {
                        # What meta.parameters lists: a keyword's parameter is
                        # passed by name, so it is not counted.
                        "param_count": len(entries),
                        PARAMETERS_KEY: entries,
                    }

                    sym = Symbol(
                        id=make_symbol_id(
                            "racket", rel_path,
                            node.start_point[0] + 1, node.end_point[0] + 1,
                            name, "function",
                        ),
                        stable_id=_racket_stable_id(
                            node, "function", name, rel_path, declared_arity(meta),
                        ),
                        name=name,
                        kind="function",
                        language="racket",
                        path=rel_path,
                        span=Span(
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        signature=signature,
                        meta=meta,
                        # INV-loguk: homoiconic head-symbol CC; LOC from span.
                        cyclomatic_complexity=compute_cyclomatic_complexity(
                            node, "racket",
                        ),
                        line_span=(
                            node.end_point[0] - node.start_point[0] + 1
                        ),
                    )
                    # The whole ``define`` form, body included.
                    self._file.add_symbol(sym, shape_from=node)
            else:
                name = _get_variable_name(node)
                if name:
                    rel_path = str(path.relative_to(self.repo_root))

                    sym = Symbol(
                        id=make_symbol_id(
                            "racket", rel_path,
                            node.start_point[0] + 1, node.end_point[0] + 1,
                            name, "variable",
                        ),
                        stable_id=_racket_stable_id(node, "variable", name, rel_path),
                        name=name,
                        kind="variable",
                        language="racket",
                        path=rel_path,
                        span=Span(
                            start_line=node.start_point[0] + 1,
                            end_line=node.end_point[0] + 1,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                    self._file.add_symbol(sym)
            return  # Don't recursively process define children

        elif _is_struct_form(node):
            name = _get_struct_name(node)
            if name:
                fields = _get_struct_fields(node)
                rel_path = str(path.relative_to(self.repo_root))

                sym = Symbol(
                    id=make_symbol_id(
                        "racket", rel_path,
                        node.start_point[0] + 1, node.end_point[0] + 1,
                        name, "class",
                    ),
                    stable_id=_racket_stable_id(node, "class", name, rel_path),
                    name=name,
                    kind="class",
                    language="racket",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    meta={"field_count": len(fields), "fields": fields},
                )
                self._file.add_symbol(sym)
            return  # Don't recursively process struct children

        # Recursively process children
        for child in node.children:
            self._extract_symbols(child, path)

    def _extract_edges(self, node: "tree_sitter.Node", path: Path) -> None:
        """Extract edges from a syntax tree node."""
        # Skip processing inside define forms' signature lists
        if _is_define_form(node):
            if _is_function_define(node):
                children = [c for c in node.children if c.type not in ("(", ")")]
                # Skip define symbol (0), skip signature list (1), process body (2+)
                for child in children[2:]:
                    self._extract_edges(child, path)
            return  # Don't process other parts of define forms

        # Look for function calls (list expressions that aren't special forms)
        if node.type == "list":
            call_name = _get_call_name(node)
            if call_name:
                # Skip special forms and built-ins
                special_forms = {
                    "define", "lambda", "let", "let*", "letrec", "let-values",
                    "if", "cond", "case", "when", "unless", "begin", "set!",
                    "quote", "quasiquote", "unquote", "unquote-splicing",
                    "and", "or", "do", "delay", "define-syntax", "let-syntax",
                    "letrec-syntax", "syntax-rules", "syntax-case", "syntax",
                    "require", "provide", "module", "module+", "module*",
                    "struct", "class", "interface", "match", "match-let",
                    "for", "for/list", "for/vector", "for/hash", "for/and",
                    "for/or", "for/sum", "for/product", "for/fold",
                    "define-values", "define-struct", "define/contract",
                }
                builtins = {
                    "+", "-", "*", "/", "=", "<", ">", "<=", ">=", "eq?",
                    "eqv?", "equal?", "not", "null?", "pair?", "list?",
                    "number?", "string?", "symbol?", "procedure?", "boolean?",
                    "car", "cdr", "cons", "list", "append", "reverse",
                    "length", "map", "filter", "foldl", "foldr", "for-each",
                    "apply", "eval", "read", "write", "display", "displayln",
                    "newline", "printf", "format", "error", "raise",
                    "string-append", "string-length", "string-ref",
                    "number->string", "string->number", "symbol->string",
                    "string->symbol", "vector", "vector-ref", "vector-set!",
                    "make-vector", "vector-length", "hash", "hash-ref",
                    "hash-set", "make-hash", "call/cc", "values", "void",
                    "first", "second", "third", "rest", "empty", "empty?",
                    "build-list", "range", "in-range", "in-list",
                }

                if call_name not in special_forms and call_name not in builtins:
                    caller_id = self._find_enclosing_function(node, path)
                    if caller_id:
                        found = self._resolver.lookup(
                            call_name, allow_suffix=False, caller_path=self._rel_path,
                        )
                        # ADR-0039: a bound call derives the ast_call_direct base; one
                        # the lookup did not bind (no definition, or a tie it refused)
                        # is unresolved (ADR-0037), deriving the unresolved base.
                        resolved = found.symbol is not None
                        callee_id = (
                            found.symbol.id if found.symbol is not None
                            else external_target("racket", call_name)[0]
                        )

                        line = node.start_point[0] + 1
                        edge = Edge.create(
                            src=caller_id,
                            dst=callee_id,
                            edge_type="calls",
                            line=line,
                            origin=PASS_ID,
                            origin_run_id=self._run_id,
                            evidence_type="ast_call_direct",
                            is_resolved=resolved,
                            evidence_lang="racket",
                            resolved_by=found.resolved_by if resolved else None,
                        )
                        self.edges.append(edge)

        # Recursively process children
        for child in node.children:
            self._extract_edges(child, path)

    def _find_enclosing_function(
        self, node: "tree_sitter.Node", path: Path
    ) -> Optional[NodeId]:
        """The id of the enclosing function: the symbol its declaration node
        declares, found by POSITION (two functions of one name on one line are
        two symbols, ``@<column>`` on the later)."""
        current = node.parent
        while current is not None:
            if _is_define_form(current) and _is_function_define(current):
                name = _get_function_name(current)
                if name:
                    sym = symbol_declared_by(current, self._functions_at)
                    return sym.id if sym is not None else None
            current = current.parent
        return None  # pragma: no cover


class RacketAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based analyzer for Racket source files.

    Extracts functions, variables, structs, and call edges.
    Uses language_pack_name for the racket grammar.
    """

    lang = "racket"
    file_patterns: ClassVar[list[str]] = ["**/*.rkt", "**/*.rktl", "**/*.rktd"]
    language_pack_name = "racket"
    # Both passes of analyze() run per file in forked workers (files_in_workers).
    own_loop_in_workers: ClassVar[bool] = True

    def analyze(self, repo_root: Path, max_files: int | None = None) -> AnalysisResult:
        """Run Racket analysis with cross-file symbol registry."""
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

        extractor = _RacketExtractor(repo_root, self)
        return extractor.analyze()


_analyzer = RacketAnalyzer()


def is_racket_tree_sitter_available() -> bool:
    """Check if tree-sitter-language-pack with Racket support is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("racket", language_state="no_taxonomy_spec")  # WI-futin
def analyze_racket(repo_root: Path) -> AnalysisResult:
    """Analyze Racket source files in a repository.

    Args:
        repo_root: Root directory of the repository to analyze

    Returns:
        AnalysisResult containing symbols, edges, and analysis metadata
    """
    return _analyzer.analyze(repo_root)
