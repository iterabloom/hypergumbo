# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scheme language analyzer using tree-sitter.

This module provides static analysis for Scheme source code, extracting symbols
(functions, variables) and edges (calls).

Scheme is a minimalist Lisp dialect that emphasizes lexical scoping and first-class
continuations. It's widely used in computer science education and research.

Implementation approach:
- Uses TreeSitterAnalyzer base class for grammar checking and parser creation
- Two-pass analysis: First pass collects all symbols and attaches docstrings
  (via populate_docstrings_from_tree); second pass extracts call edges
- ``define`` is the only binding form extracted. ``lambda``, ``let`` and the
  other special forms (plus the names in ``_BUILTINS``) are only kept out of
  call edges and produce no symbol, so ``(define f (lambda (x) ...))`` is a
  variable.

Key constructs extracted:
- (define (name args) body) - function definitions, each with a ``shape_id``
  hashed from the whole form, body included (spec §6 ``shape_id``). The
  grammar gives a form as a list of symbols, so the shape keeps the text of
  the control-flow forms (:data:`SCHEME_SHAPE_KEYWORDS`): ``(if c a b)`` and
  ``(max c a b)`` are two skeletons. The analyzer runs its own loop,
  so it calls the shared shape step (``stamp_shape_ids``) once per file.
- (define name value) - variable definitions
- (name args) - function calls

Identity (WI-tusad scheme bump): ``compute_stable_id`` finds no parameter-list
node in a ``define`` form, so every function hashed ``param_count 0`` and a
redefinition of another arity (``(define (run x))`` then ``(define (run x y))``)
tied, the per-file split pass numbered them by emission, and deleting the first
renumbered the second. A function now writes its lambda list to
``meta["parameters"]`` (:func:`lambda_list_entries`, shared with Racket) and
mints ``overload_arity.declared_arity_stable_id`` from it (``meta["param_count"]``
counts those entries, and the signature is the lambda list as written,
:func:`lambda_list_signature`); functions and
variables hash the ``define-library`` / ``library`` / ``module`` forms around
them as their scope (:func:`form_scope`; a top-level definition has none, and a
zero-parameter top-level function keeps its value). Two definitions of one name
and arity in one scope are a same-scope tie (ADR-0035 §1).

Calls: a call is resolved by the shared ``NameResolver.lookup`` over a
``HolderRegistry`` of every definition by name, with the caller's file
(ADR-0064): the one definition of the name (``resolved_by`` name), else the
one in the caller's own file (``same_file``). A name several other files
define is a tie the lookup refuses, and the call is an unresolved edge to an
``edge_target.external_target`` stand-in, as a name nothing defines is;
``import`` forms are not read as evidence.
"""

from pathlib import Path
from typing import Any, ClassVar, Iterator, Optional, Sequence, TYPE_CHECKING

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import AnalysisRun, Edge, NodeId, PASS_VERSION, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    file_outcome,
    files_in_workers,
    skipping_failed_file,
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    ancestor_labels,
    make_symbol_id,
    populate_docstrings_from_tree,
    SymbolsAt,
    stamp_shape_ids,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY,
    declared_arity,
    declared_arity_stable_id,
    nested_qualified_name,
    parameter_entry,
)
from hypergumbo_core.analyze.edge_target import external_target
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.analyze.base import node_own_text as _get_node_text
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE
from hypergumbo_core.symbol_resolution import HolderRegistry, NameResolver

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("scheme")

#: The words whose text a function's ``shape_id`` keeps
#: (``FileAnalysis.shape_keywords``): the R7RS-small expression types that
#: branch, bind, sequence or loop (section 4.1 ``lambda``, ``if``; 4.2
#: ``cond``, ``case``, ``and``, ``or``, ``when``, ``unless``, the ``let``
#: family, ``begin``, ``do``, ``case-lambda``, ``guard``, ``parameterize``,
#: ``delay``). The grammar gives each as a plain symbol, so without them
#: ``(if c a b)`` and ``(max c a b)`` would be one skeleton. Ordinary
#: procedure names are never listed. Racket extends this set.
SCHEME_SHAPE_KEYWORDS: frozenset[str] = frozenset({
    "lambda", "if", "cond", "case", "and", "or", "when", "unless", "let",
    "let*", "letrec", "letrec*", "let-values", "let*-values", "begin", "do",
    "case-lambda", "guard", "parameterize", "delay", "delay-force",
})

#: Where those words count (``FileAnalysis.shape_keyword_heads``): only as the
#: first named child of a ``list`` (brackets parse as ``list`` too), a form's
#: operator; a parameter or an argument spelled ``case`` is a name. A list
#: whose first element is not an operator is read the same way: a ``let``
#: binding ``(case 1)`` keeps ``case`` (a known residual). Racket shares it.
SCHEME_SHAPE_KEYWORD_HEADS: frozenset[str] = frozenset({"list"})


def find_scheme_files(root: Path) -> Iterator[Path]:
    """Find all Scheme files in the given directory."""
    for ext in ("*.scm", "*.ss", "*.sld", "*.sls"):
        for path in find_files(root, [ext]):
            if path.is_file():
                yield path



def _is_define_form(node: "tree_sitter.Node") -> bool:
    """Check if a list node is a define form."""
    if node.type != "list":
        return False
    children = [c for c in node.children if c.type not in ("(", ")")]
    if len(children) < 2:
        return False
    return children[0].type == "symbol" and _get_node_text(children[0]) == "define"


def _is_function_define(node: "tree_sitter.Node") -> bool:
    """Check if a define form defines a function (define (name args) body)."""
    children = [c for c in node.children if c.type not in ("(", ")")]
    if len(children) < 2:
        return False  # pragma: no cover
    # Second element should be a list (the function signature)
    return children[1].type == "list"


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


def lambda_list_entries(params: Sequence["tree_sitter.Node"]) -> list[dict[str, Any]]:
    """``meta["parameters"]`` for a Scheme-family lambda list (the nodes after
    the name in ``(define (name ...) ...)``; shared with ``racket.py``).

    A symbol is a required parameter; the one after a ``.`` (Scheme spells it
    as a symbol, Racket as a ``dot`` node) takes the rest, so it is variadic;
    a bracketed or parenthesised ``[y 1]`` is an optional parameter with a
    default. A Racket keyword (``#:scale``) and the parameter after it are
    passed by name, not position, so they are not entries: arity counts
    positions, the way Julia's keyword parameters are left out.
    """
    entries: list[dict[str, Any]] = []
    rest = keyword = False
    for child in params:
        if child.type == "dot" or (child.type == "symbol" and _get_node_text(child) == "."):
            rest = True
        elif child.type == "keyword":
            keyword = True
        elif keyword:
            keyword = False
        elif child.type == "symbol":
            entries.append(parameter_entry(_get_node_text(child), variadic=rest))
            rest = False
        elif child.type == "list":
            names = [c for c in child.children if c.type == "symbol"]
            if names:
                entries.append(parameter_entry(_get_node_text(names[0]), default=True))
    return entries


def lambda_list_signature(name: str, params: Sequence["tree_sitter.Node"]) -> str:
    """The ``signature`` of ``(define (name ...) ...)``: the lambda list as
    written (``(define (f x [y 1] #:k k . more) ...)``; shared with
    ``racket.py``). It listed only the plain symbols, so an optional
    ``[y 1]`` and a Racket keyword were missing and a keyword's parameter
    read as positional."""
    spelled = " ".join(" ".join(_get_node_text(p).split()) for p in params)
    return f"(define ({name}{' ' if spelled else ''}{spelled}) ...)"


def form_scope(node: "tree_sitter.Node", heads: frozenset[str]) -> list[str]:
    """The labels of the forms enclosing ``node`` whose head symbol is in
    ``heads`` (``define-library``, Racket's ``module+`` ...), outermost first:
    a Scheme-family definition's scope chain (WI-tusad). A form's label is
    its second element, the module or library name, as written."""
    def label_of(form: "tree_sitter.Node") -> Optional[str]:
        if form.type != "list":
            return None
        items = [c for c in form.children if c.type not in ("(", ")", "[", "]")]
        if len(items) < 2 or items[0].type != "symbol" or _get_node_text(items[0]) not in heads:
            return None
        return " ".join(_get_node_text(items[1]).split())
    return ancestor_labels(node, label_of)


def _signature_nodes(node: "tree_sitter.Node") -> list["tree_sitter.Node"]:
    """The lambda list of a ``(define (name ...) ...)`` form: what follows the
    name in the signature list."""
    children = [c for c in node.children if c.type not in ("(", ")")]
    sig_children = [c for c in children[1].children if c.type not in ("(", ")")]
    return sig_children[1:]


#: Forms that open a scope around the definitions inside them: an R7RS
#: library and R6RS / Chicken-style modules.
_SCOPE_FORMS = frozenset({"define-library", "library", "module"})


def _get_variable_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the variable name from a variable define form."""
    children = [c for c in node.children if c.type not in ("(", ")")]
    if len(children) < 2:
        return None  # pragma: no cover
    if children[1].type == "symbol":
        return _get_node_text(children[1])
    return None  # pragma: no cover


def _get_call_name(node: "tree_sitter.Node") -> Optional[str]:
    """Get the function name from a call expression."""
    children = [c for c in node.children if c.type not in ("(", ")")]
    if children and children[0].type == "symbol":
        return _get_node_text(children[0])
    return None  # pragma: no cover


def _extract_scheme_symbols(
    node: "tree_sitter.Node",
    path: Path,
    repo_root: Path,
    analysis: FileAnalysis,
    analyzer: "SchemeAnalyzer",
) -> None:
    """Add the symbols under a syntax tree node to ``analysis`` (recursive).

    A function hands over its whole ``define`` form, the body included, for
    its ``shape_id`` (``add_symbol``'s ``shape_from``: shape only, the
    docstring stays :func:`populate_docstrings_from_tree`'s).
    """
    if _is_define_form(node):
        if _is_function_define(node):
            name = _get_function_name(node)
            if name:
                lambda_list = _signature_nodes(node)
                signature = lambda_list_signature(name, lambda_list)
                rel_path = str(path.relative_to(repo_root))
                entries = lambda_list_entries(lambda_list)
                meta: dict[str, Any] = {
                    # What meta.parameters lists: the ``.`` of a rest list
                    # (``(f a . rest)``, a symbol in this grammar) is not one.
                    "param_count": len(entries),
                    PARAMETERS_KEY: entries,
                }

                sym = Symbol(
                    id=make_symbol_id(
                        "scheme", rel_path,
                        node.start_point[0] + 1, node.end_point[0] + 1,
                        name, "function",
                    ),
                    stable_id=declared_arity_stable_id(
                        kind="function", lang="scheme", path=rel_path, name=name,
                        qualified_name=nested_qualified_name(
                            form_scope(node, _SCOPE_FORMS), name,
                        ),
                        arity=declared_arity(meta),
                    ),
                    name=name,
                    kind="function",
                    language="scheme",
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
                    # INV-loguk: homoiconic head-symbol CC; LOC from the span.
                    cyclomatic_complexity=compute_cyclomatic_complexity(
                        node, "scheme",
                    ),
                    line_span=node.end_point[0] - node.start_point[0] + 1,
                )
                analysis.add_symbol(sym, shape_from=node)
        else:
            name = _get_variable_name(node)
            if name:
                rel_path = str(path.relative_to(repo_root))

                sym = Symbol(
                    id=make_symbol_id(
                        "scheme", rel_path,
                        node.start_point[0] + 1, node.end_point[0] + 1,
                        name, "variable",
                    ),
                    stable_id=declared_arity_stable_id(
                        kind="variable", lang="scheme", path=rel_path, name=name,
                        qualified_name=nested_qualified_name(
                            form_scope(node, _SCOPE_FORMS), name,
                        ),
                        arity=None,
                    ),
                    name=name,
                    kind="variable",
                    language="scheme",
                    path=rel_path,
                    span=Span(
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                analysis.add_symbol(sym)
        return  # Don't recursively process define children

    # Recursively process children
    for child in node.children:
        _extract_scheme_symbols(child, path, repo_root, analysis, analyzer)


# Scheme special forms and builtins that should not generate call edges
_SPECIAL_FORMS = frozenset({
    "define", "lambda", "let", "let*", "letrec", "if", "cond",
    "case", "begin", "set!", "quote", "quasiquote", "unquote",
    "unquote-splicing", "and", "or", "do", "delay", "define-syntax",
    "let-syntax", "letrec-syntax", "syntax-rules", "syntax-case",
    "import", "export", "library", "define-library",
})

_BUILTINS = frozenset({
    "+", "-", "*", "/", "=", "<", ">", "<=", ">=",
    "eq?", "eqv?", "equal?", "not", "null?", "pair?",
    "list?", "number?", "string?", "symbol?", "procedure?",
    "car", "cdr", "cons", "list", "append", "reverse",
    "length", "map", "filter", "fold", "for-each",
    "apply", "eval", "read", "write", "display", "newline",
    "error", "string-append", "string-length", "string-ref",
    "number->string", "string->number", "symbol->string",
    "string->symbol", "vector", "vector-ref", "vector-set!",
    "make-vector", "vector-length", "call/cc",
    "call-with-current-continuation", "values", "call-with-values",
})


def _find_enclosing_function(
    node: "tree_sitter.Node", functions_at: SymbolsAt,
) -> Optional[NodeId]:
    """The id of the enclosing function: the symbol its declaration node
    declares, found by POSITION (two functions of one name on one line are
    two symbols, ``@<column>`` on the later)."""
    current = node.parent
    while current is not None:
        if _is_define_form(current) and _is_function_define(current):
            name = _get_function_name(current)
            if name:
                sym = symbol_declared_by(current, functions_at)
                return sym.id if sym is not None else None
        current = current.parent
    return None  # pragma: no cover


def _extract_scheme_edges(
    node: "tree_sitter.Node",
    path: Path,
    repo_root: Path,
    resolver: NameResolver,
    run_id: str,
    edges: list[Edge],
    analyzer: "SchemeAnalyzer",
    functions_at: SymbolsAt,
) -> None:
    """Extract edges from a syntax tree node (recursive)."""
    # Skip processing inside define forms' signature lists
    if _is_define_form(node):
        # For function defines, only process the body (skip the signature)
        if _is_function_define(node):
            children = [c for c in node.children if c.type not in ("(", ")")]
            # Skip define symbol (0), skip signature list (1), process body (2+)
            for child in children[2:]:
                _extract_scheme_edges(child, path, repo_root, resolver, run_id, edges, analyzer, functions_at)
        return  # Don't process other parts of define forms

    # Look for function calls (list expressions that aren't special forms)
    if node.type == "list":
        call_name = _get_call_name(node)
        if call_name:
            if call_name not in _SPECIAL_FORMS and call_name not in _BUILTINS:
                caller_id = _find_enclosing_function(node, functions_at)
                if caller_id:
                    found = resolver.lookup(
                        call_name, allow_suffix=False,
                        caller_path=str(path.relative_to(repo_root)),
                    )
                    # ADR-0039: a bound call derives the ast_call_direct base; one
                    # the lookup did not bind (no definition, or a tie it refused)
                    # is unresolved (ADR-0037), deriving the unresolved base.
                    resolved = found.symbol is not None
                    callee_id = (
                        found.symbol.id if found.symbol is not None
                        else external_target("scheme", call_name)[0]
                    )

                    line = node.start_point[0] + 1
                    edge = Edge.create(
                        src=caller_id,
                        dst=callee_id,
                        edge_type="calls",
                        line=line,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        evidence_type="ast_call_direct",
                        is_resolved=resolved,
                        evidence_lang="scheme",
                        resolved_by=found.resolved_by if resolved else None,
                    )
                    edges.append(edge)

    # Recursively process children
    for child in node.children:
        _extract_scheme_edges(child, path, repo_root, resolver, run_id, edges, analyzer, functions_at)


class SchemeAnalyzer(TreeSitterAnalyzer):
    """Analyzer for Scheme source files using TreeSitterAnalyzer base class."""

    lang = "scheme"
    file_patterns: ClassVar[list[str]] = ["*.scm", "*.ss", "*.sld", "*.sls"]
    language_pack_name = "scheme"
    #: ``analyze`` shares both passes' files among forked workers.
    own_loop_in_workers: ClassVar[bool] = True

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """Override analyze for Scheme's recursive tree walking."""
        import time as _time
        import warnings

        start_time = _time.time()
        run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

        if not self._check_grammar_available():
            warnings.warn(
                f"{self.lang} analysis skipped: grammar not available. "
                f"Install the required tree-sitter grammar package.",
                UserWarning,
                stacklevel=2,
            )
            run.duration_ms = int((_time.time() - start_time) * 1000)
            return AnalysisResult(
                run=run,
                skipped=True,
                skip_reason=f"{self.lang} tree-sitter grammar not available",
                skip_reason_code=DEPENDENCY_UNAVAILABLE,
            )

        scheme_files = list(find_scheme_files(repo_root))
        if not scheme_files:
            return AnalysisResult()

        parser = self._create_parser()
        symbols: list[Symbol] = []
        edges: list[Edge] = []
        # Every definition of each name: a name two files define is a tie
        # the lookup sees, not the one collected last (ADR-0064).
        symbol_registry: dict[str, Symbol] = HolderRegistry()

        # Pass 1: Collect all symbols. One FileAnalysis per file: its
        # ``add_symbol`` gives a second same-name declaration on one line its
        # ``@<column>`` (ADR-0036 Ruling 1) before the edge pass reads an id
        # off a symbol, and the shared shape step hashes what it was handed.
        def symbols_of(path: Path) -> list[Symbol]:
            """The file's symbols, as far as its reading got (a file that
            raises keeps the symbols it had found)."""
            analysis = FileAnalysis(
                shape_keywords=SCHEME_SHAPE_KEYWORDS,
                shape_keyword_heads=SCHEME_SHAPE_KEYWORD_HEADS,
            )
            with skipping_failed_file(run, str(path.relative_to(repo_root)), "symbols"):
                content = path.read_bytes()
                tree = parser.parse(content)
                _extract_scheme_symbols(tree.root_node, path, repo_root, analysis, self)
                stamp_shape_ids(analysis)
                populate_docstrings_from_tree(tree.root_node, content, analysis.symbols)
            return analysis.symbols

        # Each pass of a file reads only the file and what Pass 1 of every
        # file built: forked workers may share the files out
        # (``files_in_workers``), and the results are added here in file
        # order, as a serial loop adds them.
        outcomes = files_in_workers(scheme_files, symbols_of, run)
        for index, path in enumerate(scheme_files):
            symbols.extend(file_outcome(outcomes, index, path, symbols_of, run))

        # Build symbol registry
        for sym in symbols:
            symbol_registry[sym.name] = sym
        resolver = NameResolver(symbol_registry)

        # Pass 2: Extract edges
        def edges_of(path: Path) -> list[Edge]:
            """The file's edges, as far as its reading got."""
            file_edges: list[Edge] = []
            with skipping_failed_file(run, str(path.relative_to(repo_root)), "edges"):
                content = path.read_bytes()
                tree = parser.parse(content)
                _extract_scheme_edges(
                    tree.root_node, path, repo_root,
                    resolver, run.execution_id, file_edges, self,
                    # Callers by declaration POSITION (:func:`symbols_at`).
                    symbols_at(symbols, str(path.relative_to(repo_root))),
                )
            return file_edges

        outcomes = files_in_workers(scheme_files, edges_of, run)
        for index, path in enumerate(scheme_files):
            edges.extend(file_outcome(outcomes, index, path, edges_of, run))

        run.duration_ms = int((_time.time() - start_time) * 1000)

        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            run=run,
        )


_analyzer = SchemeAnalyzer()


def is_scheme_tree_sitter_available() -> bool:
    """Check if tree-sitter-language-pack with Scheme support is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("scheme", language_state="no_taxonomy_spec")  # WI-futin
def analyze_scheme(repo_root: Path) -> AnalysisResult:
    """Analyze Scheme source files in a repository.

    Args:
        repo_root: Root directory of the repository to analyze

    Returns:
        AnalysisResult containing symbols, edges, and analysis metadata
    """
    return _analyzer.analyze(repo_root)
