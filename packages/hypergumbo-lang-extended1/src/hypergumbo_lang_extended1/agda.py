# SPDX-License-Identifier: AGPL-3.0-or-later
"""Agda analysis pass on the language pack's tree-sitter-agda grammar.

This analyzer uses tree-sitter to parse Agda files and extract:
- Module declarations
- Function definitions (including theorems, lemmas, postulates, primitives)
- Data type definitions
- Record type definitions and record field declarations
- Import statements (open import, import), including ``renaming (x to y)``
  clauses, which feed alias resolution so a renamed import still resolves
- Type signatures, captured onto the symbol's ``signature`` field
- Reference relationships from both pattern clause bodies AND type signatures

Cyclomatic complexity and line span are stamped for callables only (INV-loguk).
Agda's grammar has no decision-point nodes at all (control flow is mixfix
identifiers), so a callable's complexity is always the base value 1.

Agda is a dependently typed programming language and proof assistant.
Unlike typical programming languages, "calls" are less meaningful than
"references" (dependencies between theorems/lemmas). We model theorem
dependencies as "references" edges rather than "calls".

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Parse all files, extract all symbols into global registry
2. Pass 2: Detect imports and references

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Agda-specific extraction
logic.

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate orchestration code
- Optional dependency keeps base install lightweight
- The grammar is the language pack's build of tree-sitter-agda, not the
  ``tree-sitter-agda`` 1.3.3 wheel (see "Grammar" below)
- Two-pass allows cross-file resolution
- References model fits proof languages better than calls

Agda-Specific Considerations
---------------------------
- Agda has modules with hierarchical names
- Functions can have type signatures on separate lines
- Data types have constructors as separate function-like entries
- Records have fields and potentially a constructor
- Postulates are axioms (functions without implementation)
- Import can be `open import`, `import`, with using/hiding/renaming
- A ``primitive`` block's entries are ``type_signature`` nodes (one
  ``field_name`` per declared name), emitted as functions
- A signature of several names declares one symbol per name: ``t f : B`` the
  functions ``t`` and ``f`` (one ``atom`` each in its ``function_name``),
  ``tt ff : B`` in a ``data`` body two constructors, ``field x y : B`` two
  fields; each takes the signature's references (history: WI-joful-ropar)

Grammar
-------
The grammar is the upstream tree-sitter-agda that tree-sitter-language-pack
builds (``language_pack_name``), a later commit of the same repository than
the ``tree-sitter-agda`` 1.3.3 wheel on PyPI (the wheel's only release). The
two have the same node kinds and no fields, so this module reads either; the
later commit carries an upstream fix to the layout scanner, and fewer files
parse through error recovery under it. Under 1.3.3 a layout block of one
entry (``data Unit : Set where / tt : Unit``, a one-line ``postulate``)
splits the next signature into two ``function`` nodes, so that declaration
is not emitted (INV-vokir), and nested layout blocks lose or misplace their
scope chains (WI-molon). Neither grammar parses every file: a file parsed through error recovery is
reported in ``limits.failed_files`` with a ``partial_parse`` reason.

Scope and identity (INV-kagib, WI-tusad)
----------------------------------------
A declaration's scope chain is the named blocks it sits in, outermost first:
nested ``module M where`` blocks, the ``data`` type a constructor belongs to,
the ``record`` a field belongs to, and, for a function bound in a ``where``
block, the function whose clause holds it. ``private`` / ``postulate`` /
``mutual`` / ``abstract`` blocks are transparent, and the file's own
``module X where`` header encloses nothing in the grammar.

An anonymous module (``module _ (X : Set) where``, ``module _ where``) is
transparent too, and is not a symbol (WI-bokud). It is a scoping device, not a
declaration: Agda puts its contents in the enclosing module, each taking the
telescope as extra parameters, so ``f`` in a ``module _`` inside ``module A``
is ``A.f`` and is looked up as ``A.f``. The rule holds with or without
parameters, nested in another anonymous module, inside a named module or a
record, and inside or around a ``private`` block. Emitted as a module named
``_`` (``A._`` when nested), two of them would tie on that name and be split
by order, so deleting the first would move the second's stable_id.

Every declaration is emitted, same-name ones included: ``run`` in ``module
B`` beside ``run`` in ``module A``, the ``field fst`` of a second record.
Keeping only the first symbol of a name per file would drop them. (A forward ``data D : Set`` is a ``data_signature`` node, not emitted, so the
later ``data D where`` is the one data symbol.) Two declarations with one
chain (a ``go`` in the ``where`` block of each of two clauses of ``run``) are
a same-scope tie the per-file occurrence pass orders. Every ``where`` block
nests under the clause that owns it, later blocks included (two top-level
functions, two clauses of one function, a block after a one-entry layout
block); nested ``module`` / ``record`` / ``data`` blocks keep the chain of the
module around them and of the code after them (WI-molon). Under the 1.3.3
wheel both fail after a layout-scanner error (see "Grammar"). Names
carry the chain where code outside the block uses it: ``A.run``, ``Pair.fst``
(a field), ``A.Tree`` (a data type in a nested module). A constructor is in
scope in its module under its bare name, so it is named ``zero`` (``A.zero``
in a nested module) while its chain holds the data type (``Nat.zero``), and
two data types' same-name constructors stay apart. A ``where``-bound function
keeps its bare name (``go``) and holds the enclosing function in its chain
(``A.run/go``). A nested module is named the same way (``A.C``; INV-fabih):
under its bare name, ``module C`` in modules ``A`` and ``B`` would share one
table key, and deleting ``A`` would move ``B.C``'s id. Its id is the backstop's module table formula over that name.

Functions, constructors, postulates, data types, records and fields mint the
ADR-0035 producer stable_id through ``overload_arity.declared_arity_stable_id``
over the chain (no arity: Agda resolves names by scope, never by argument
count, so the chain alone separates same-name declarations). Reference edges
take their source from the declaration the clause or signature belongs to,
looked up by chain within the file, not by a repo-wide bare-name lookup.

Shape (spec §6 ``shape_id``, WI-gifak)
--------------------------------------
No one node spans a definition: the grammar gives the type signature and each
pattern clause as SIBLING ``function`` nodes (decision D8). A function's shape
is computed by the shared shape step from the run the signature heads
(:func:`_definition_run`): the signature, then every later sibling clause that
defines the name, prefix (``run x = ...``) or mixfix (``zero + n = ...``,
``suc m + n = ...``: a hole may hold an application of several atoms),
each with the ``...`` clauses of its ``with`` block, in source order; a
clause's ``where`` block is inside it. The run goes to
``FileAnalysis.add_symbol`` as ``shape_from``, which also gives the later of
two same-name declarations on one line its ``@<column>`` id. A function with
no clause carries none, and neither does a data constructor, a postulate or a
``primitive``: each is a type signature with no body, and a shape of the
signature alone would put every declaration of one type in one cluster.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_symbol_id,
    node_text,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import declared_arity_stable_id
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("agda")


def find_agda_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Agda files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def _make_module_id(module_name: str) -> str:
    """Generate ID for an Agda module (used as import edge target)."""
    return f"agda:{module_name}:0-0:module:module"


def _get_function_name_from_lhs(lhs_node: "tree_sitter.Node", source: bytes) -> str:
    """Extract function name from function lhs.

    In Agda, function signatures look like:
        double : Nat -> Nat

    Where 'lhs' contains either:
    - A 'function_name' child (for type signatures)
    - An 'atom' child as first element (for pattern clauses)
    """
    # Try function_name first (type signature)
    fn_name = find_child_by_type(lhs_node, "function_name")
    if fn_name:
        return node_text(fn_name, source).strip()

    # Try first atom (pattern clause like "double zero = zero")
    for child in lhs_node.children:  # pragma: no cover - pattern clause case
        if child.type == "atom":
            text = node_text(child, source).strip()
            # Skip if it looks like a pattern (contains parens)
            if "(" not in text:
                return text
            break

    return ""  # pragma: no cover - defensive fallback


def _signature_names(lhs_node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Every name a type signature declares: ``t f : B`` declares ``t`` and ``f``.

    The signature's ``function_name`` holds one ``atom`` per declared name,
    each its own symbol, never one function named ``t f``. A
    ``function_name`` with no ``atom`` (none was seen) keeps its text as the one name (:func:`_get_function_name_from_lhs`).
    (history: WI-joful-ropar)
    """
    fn_name = find_child_by_type(lhs_node, "function_name")
    atoms = [c for c in fn_name.children if c.type == "atom"] if fn_name else []
    names = _declared_name_list([node_text(atom, source).strip() for atom in atoms])
    if names is None:
        name = _get_function_name_from_lhs(lhs_node, source)
        return [name] if name else []
    return names


#: Tokens Agda reserves, which no declared name is. A "name" that is one of
#: them, or that opens a comment (``--``), says the grammar misread the
#: signature (``field app : ∀ i → ...`` written on the ``field`` line is read
#: as the field names ``:``, ``∀``, ``i``, ``→``, ...).
_AGDA_RESERVED = frozenset({
    ":", "=", "|", "->", "→", "\\", "λ", "∀", "@", ".", ";", "{", "}", "(", ")",
    "⦃", "⦄",
})


def _declared_name_list(names: list[str]) -> Optional[list[str]]:
    """*names* when they are two or more declared names, else None.

    FAIL CLOSED: a list holding a reserved token or a comment is a misread
    signature, and the caller then emits one name, so a
    misparse never turns into a run of symbols named ``:`` and ``→``.
    """
    if len(names) < 2 or any(
        not name or name in _AGDA_RESERVED or name.startswith("--") for name in names
    ):
        return None
    return names


def _is_type_signature(rhs_node: "tree_sitter.Node", source: bytes) -> bool:
    """Check if this function node is a type signature (starts with :)."""
    text = node_text(rhs_node, source).strip()
    return text.startswith(":")


def _extract_agda_signature(
    rhs_node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract type signature from an Agda function rhs node.

    Agda type signatures look like:
        double : Nat -> Nat
        add : Nat -> Nat -> Nat

    The rhs node contains:
    - : token
    - expr (the type expression like "Nat -> Nat")

    Returns signature like ": Nat -> Nat".
    """
    # The rhs node text already starts with ":"
    sig_text = node_text(rhs_node, source).strip()
    if sig_text.startswith(":"):
        return sig_text
    return None  # pragma: no cover - defensive, called only for type signatures


def _clause_name(node: "tree_sitter.Node", source: bytes) -> str:
    """The name a pattern clause (``run x = ...``) defines: its first ``qid`` atom."""
    lhs = find_child_by_type(node, "lhs")
    if lhs is None:
        return ""  # pragma: no cover - a function node always has an lhs
    for child in lhs.children:
        if child.type == "atom":
            qid_node = find_child_by_type(child, "qid")
            if qid_node:
                return node_text(qid_node, source).strip()
    return ""  # pragma: no cover - a clause's lhs opens with a name atom


def _block_name(node: "tree_sitter.Node", source: bytes) -> str:
    """The name a ``module`` / ``data`` / ``record`` block adds to a chain."""
    field = {"module": "module_name", "data": "data_name", "record": "record_name"}
    name_node = find_child_by_type(node, field[node.type])
    if name_node is None:
        return ""  # pragma: no cover - every such block names itself
    text = node_text(name_node, source).strip()
    return "" if text == "_" else text


def _scope_chain(node: "tree_sitter.Node", source: bytes) -> tuple[str, str, bool]:
    """``(name prefix, chain prefix, is_local)`` of the declaration ``node``.

    The chain prefix joins the enclosing ``module`` / ``data`` / ``record`` names
    with ``.`` and an enclosing function (a ``where`` block's owner) with ``/``;
    ``is_local`` says a function encloses ``node``. The name prefix is the part
    of the chain code outside the block uses: the modules and records, not the
    ``data`` type (a constructor is in scope in its module under its bare name).
    See the module docstring.
    """
    name_parts: list[str] = []
    chain_parts: list[str] = []
    is_local = False
    current = node.parent
    while current is not None:
        if current.type in ("module", "data", "record"):
            name = _block_name(current, source)
            if name:
                chain_parts.append(name + ".")
                if current.type != "data":
                    name_parts.append(name + ".")
        elif current.type == "function":
            name = _clause_name(current, source)
            if name:
                chain_parts.append(name + "/")
                is_local = True
        current = current.parent
    return (
        "".join(reversed(name_parts)), "".join(reversed(chain_parts)), is_local,
    )


def _declared_names(
    node: "tree_sitter.Node", source: bytes, name: str,
) -> tuple[str, str]:
    """``(symbol name, scope chain)`` for a declaration named ``name``."""
    name_prefix, chain_prefix, is_local = _scope_chain(node, source)
    return (name if is_local else name_prefix + name), chain_prefix + name


def _extract_symbols_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    run_id: str,
) -> FileAnalysis:
    """Extract all symbols from a parsed Agda file.

    Detects:
    - module: Module declarations
    - function: Function/theorem type signatures, primitives
    - data: Data type definitions
    - record: Record type definitions
    - field: Record field declarations
    """
    analysis = FileAnalysis()

    def add_symbol(
        node: "tree_sitter.Node",
        name: str,
        kind: str,
        meta: dict[str, Any] | None = None,
        signature: Optional[str] = None,
        shape_from: Optional[list["tree_sitter.Node"]] = None,
    ) -> None:
        """Add one symbol for the declaration ``node``; ``shape_from`` is the
        run its ``shape_id`` is computed from (:func:`_definition_run`)."""
        if not name:
            return  # pragma: no cover - callers pass a non-empty name
        raw = name
        if kind == "module":
            # The backstop's table formula over the name, which carries the
            # enclosing modules (``A.C``) like every other declaration's
            # (INV-fabih: the bare ``C`` of two nested modules would tie).
            name, chain = _declared_names(node, source, name)
            stable_id = None
        else:
            name, chain = _declared_names(node, source, name)
            stable_id = declared_arity_stable_id(
                kind=kind, lang="agda", path=file_path,
                name=raw, qualified_name=chain, arity=None,
            )

        start_line = node.start_point[0] + 1
        end_line = node.end_point[0] + 1
        span = Span(
            start_line=start_line,
            end_line=end_line,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        )
        sym_id = make_symbol_id("agda", file_path, start_line, end_line, name, kind)
        # INV-loguk: CC only for callables. Agda's grammar has no decision-point
        # node types (control flow is mixfix identifiers), so compute_cyclomatic_
        # complexity returns base 1 here — non-null, which is the honest value
        # for the emitted type-signature node. Gated so package/data/record/field
        # (non-callables sharing this helper) keep CC/LOC None.
        _is_callable = kind == "function"
        sym = Symbol(
            id=sym_id,
            stable_id=stable_id,
            name=name,
            kind=kind,
            language="agda",
            path=file_path,
            span=span,
            origin=PASS_ID,
            origin_run_id=run_id,
            signature=signature,
            cyclomatic_complexity=(
                compute_cyclomatic_complexity(node, "agda") if _is_callable else None
            ),
            line_span=(end_line - start_line + 1) if _is_callable else None,
        )
        if meta:
            sym.meta = meta
        analysis.add_symbol(sym, shape_from=shape_from)

    def _is_inside_data(node: "tree_sitter.Node") -> bool:
        """Check if node is inside a data declaration."""
        current = node.parent
        while current is not None:
            if current.type == "data":
                return True
            current = current.parent
        return False  # pragma: no cover - defensive

    def _is_inside_postulate(node: "tree_sitter.Node") -> bool:
        """Check if node is inside a postulate block."""
        current = node.parent
        while current is not None:
            if current.type == "postulate":
                return True
            current = current.parent
        return False  # pragma: no cover - defensive

    for node in iter_tree(tree.root_node):
        if node.type == "module":
            # Module declaration
            name_node = find_child_by_type(node, "module_name")
            if name_node:
                # Get the qid inside module_name
                qid = find_child_by_type(name_node, "qid")
                if qid:
                    name = node_text(qid, source).strip()
                else:  # pragma: no cover - fallback when no qid
                    name = node_text(name_node, source).strip()
                # ``module _ ... where`` declares nothing (WI-bokud): its
                # contents belong to the enclosing module. See the docstring.
                if name != "_":
                    add_symbol(node, name, "module")

        elif node.type == "function":
            # Function declaration (type signature or pattern clause)
            lhs = find_child_by_type(node, "lhs")
            rhs = find_child_by_type(node, "rhs")
            if lhs and rhs:
                # Only extract type signatures (name : Type), not pattern clauses
                if _is_type_signature(rhs, source):
                    for name in _signature_names(lhs, source):
                        sig = _extract_agda_signature(rhs, source)
                        # Determine if this is a constructor or postulate
                        if _is_inside_data(node):
                            add_symbol(node, name, "function", {"is_constructor": True}, signature=sig)
                        elif _is_inside_postulate(node):
                            add_symbol(node, name, "function", {"is_postulate": True}, signature=sig)
                        else:
                            add_symbol(
                                node, name, "function", signature=sig,
                                shape_from=_definition_run(node, name, source),
                            )

        elif node.type == "data":
            # Data type definition
            name_node = find_child_by_type(node, "data_name")
            if name_node:
                name = node_text(name_node, source).strip()
                add_symbol(node, name, "data")

        elif node.type == "record":
            # Record type definition
            name_node = find_child_by_type(node, "record_name")
            if name_node:
                name = node_text(name_node, source).strip()
                add_symbol(node, name, "record")

        elif node.type == "type_signature":
            # A ``primitive`` block's entry: one ``field_name`` per declared
            # name (``primitive / primA primB : Set``), then ``:`` and the type.
            expr_node = find_child_by_type(node, "expr")
            sig = ": " + node_text(expr_node, source).strip() if expr_node else None
            for child in node.children:
                if child.type == "field_name":
                    add_symbol(node, node_text(child, source).strip(), "function", signature=sig)

        elif node.type == "signature":
            # Record field declaration (inside fields block): one
            # ``field_name`` per declared field (``field x y : B``), as a
            # ``primitive`` entry has.
            expr_node = find_child_by_type(node, "expr")
            sig = ": " + node_text(expr_node, source).strip() if expr_node else None
            written = [
                node_text(child, source).strip()
                for child in node.children if child.type == "field_name"
            ]
            for fname in _declared_name_list(written) or written[:1]:
                add_symbol(node, fname, "field", signature=sig)

    return analysis


def _clause_matches(clause: "tree_sitter.Node", name: str, source: bytes) -> bool:
    """Whether the pattern clause ``clause`` defines ``name``.

    A prefix clause (``run x = ...``, ``_+_ m n = ...``) opens with the name.
    A mixfix one (``zero + n = ...``, ``suc m + n = ...``) writes the name's
    parts between its holes (:func:`_mixfix_matches`).
    """
    lhs = find_child_by_type(clause, "lhs")
    if lhs is None:
        return False  # pragma: no cover - a function node always has an lhs
    atoms = [node_text(c, source).strip() for c in lhs.children if c.type == "atom"]
    if atoms and atoms[0] == name:
        return True
    return _mixfix_matches(name, atoms)


def _mixfix_matches(name: str, atoms: list[str]) -> bool:
    """Whether ``atoms``, a clause's left-hand side, spell the mixfix ``name``.

    The name's parts (``+`` in ``_+_``; ``if``, ``then``, ``else`` in
    ``if_then_else_``) must be atoms, in order, at positions that leave every
    hole at least one atom: a hole holds a pattern, which may be an
    application of several atoms (``suc m`` in ``suc m + n``). A name with no
    hole is not mixfix.
    """
    tokens = name.replace("_", " _ ").split()
    if "_" not in tokens or tokens == ["_"]:
        return False

    def match(t: int, a: int) -> bool:
        if t == len(tokens):
            return a == len(atoms)
        if tokens[t] != "_":
            return a < len(atoms) and atoms[a] == tokens[t] and match(t + 1, a + 1)
        # A hole takes one atom or more; the last hole takes all that is left.
        return any(match(t + 1, end) for end in range(a + 1, len(atoms) + 1))

    return match(0, 0)


def _definition_run(
    signature: "tree_sitter.Node", name: str, source: bytes,
) -> Optional[list["tree_sitter.Node"]]:
    """The run of sibling nodes a function's ``shape_id`` is computed from.

    The grammar gives a definition as SIBLING ``function`` nodes: the type
    signature, then one pattern clause per equation (WI-gifak decision D8).
    The run is the signature and every later sibling clause that defines
    ``name`` (:func:`_clause_matches`), each followed by the ``...`` clauses of
    its ``with`` block, in source order. None when no clause defines it: a
    signature alone has no body, and a shape from it would put every
    declaration of one type in one cluster.
    """
    parent = signature.parent
    if parent is None:
        return None  # pragma: no cover - a signature always has a parent
    run: list["tree_sitter.Node"] = [signature]
    continuing = False
    after = False
    for sibling in parent.children:
        if sibling == signature:
            after = True
            continue
        if not after or sibling.type != "function":
            continue
        rhs = find_child_by_type(sibling, "rhs")
        if rhs is not None and _is_type_signature(rhs, source):
            continuing = False
            continue
        if _clause_matches(sibling, name, source):
            run.append(sibling)
            continuing = True
        elif continuing and _clause_matches(sibling, "...", source):
            run.append(sibling)
        else:
            continuing = False
    return run if len(run) > 1 else None


def _extract_renamings(
    directive_node: "tree_sitter.Node",
    source: bytes,
    module_name: str,
) -> dict[str, str]:
    """Extract renaming aliases from an import directive.

    Agda renaming syntax:
        open import Data.List renaming (map to listMap; filter to listFilter)

    The import_directive node contains:
    - renaming keyword
    - ( ... ) with pairs of "original_name to new_name"

    Returns dict mapping alias (new_name) to qualified path (module.original).
    """
    aliases: dict[str, str] = {}

    for child in directive_node.children:
        if child.type == "renaming":
            # This is a renaming node inside import_directive
            # Structure: id (original), 'to', id (alias)
            ids = [c for c in child.children if c.type == "id"]
            if len(ids) >= 2:
                original_name = node_text(ids[0], source).strip()
                alias_name = node_text(ids[1], source).strip()
                # Map alias to qualified path: Module.original_name
                aliases[alias_name] = f"{module_name}.{original_name}"

    return aliases


def _reference_target(
    ref_name: str, file_by_name: dict[str, Symbol], resolver: "NameResolver",
) -> tuple[Optional[Symbol], float]:
    """The symbol a reference to ``ref_name`` binds, with its match grade:
    this file's definition of that name (exact) before the repo-wide
    resolver's answer."""
    own = file_by_name.get(ref_name)
    if own is not None:
        return own, resolver.CONFIDENCE_EXACT
    result = resolver.lookup(ref_name)
    return result.symbol, result.confidence


def _extract_edges_from_file(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: str,
    file_symbols: list[Symbol],
    resolver: "NameResolver",
    run_id: str,
) -> tuple[list[Edge], dict[str, str]]:
    """Extract import and reference edges from a parsed Agda file.

    Detects:
    - import: Import statements (open import, import)
    - references: Pattern clause body references
    - references: Type signature references

    Each reference's resolution_score is its match grade: exact for this
    file's definition of the name, else the repo-wide resolver's grade.

    Type signature scanning is critical for Agda because types carry
    architectural dependencies (e.g., ``f : Vec A n → Vec B n`` depends
    on Vec). Without this, symbols referenced only in signatures appear
    as orphans.

    Returns (edges, import_aliases) where import_aliases maps renamed
    symbols to their qualified module paths for path_hint resolution.
    """
    edges: list[Edge] = []
    import_aliases: dict[str, str] = {}
    file_id = make_file_id("agda", file_path)

    for node in iter_tree(tree.root_node):
        if node.type == "open":
            # open import ... statement
            import_node = find_child_by_type(node, "import")
            if import_node:
                module_name_node = find_child_by_type(import_node, "module_name")
                if module_name_node:
                    module_name = node_text(module_name_node, source).strip()
                    module_id = _make_module_id(module_name)
                    edge = Edge.create(
                        src=file_id,
                        dst=module_id,
                        edge_type="imports",
                        line=node.start_point[0] + 1,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        evidence_type="open_import",
                    )
                    edges.append(edge)

                    # Extract renaming aliases from import_directive
                    directive = find_child_by_type(node, "import_directive")
                    if directive:
                        renamings = _extract_renamings(directive, source, module_name)
                        import_aliases.update(renamings)

        elif node.type == "import":
            # Plain import statement (not inside open)
            # Check parent is not 'open'
            if node.parent and node.parent.type != "open":
                module_name_node = find_child_by_type(node, "module_name")
                if module_name_node:
                    module_name = node_text(module_name_node, source).strip()
                    module_id = _make_module_id(module_name)
                    edge = Edge.create(
                        src=file_id,
                        dst=module_id,
                        edge_type="imports",
                        line=node.start_point[0] + 1,
                        origin=PASS_ID,
                        origin_run_id=run_id,
                        evidence_type="import",
                    )
                    edges.append(edge)

    # Reference edges from both pattern clauses AND type signatures.
    # In Agda, type signatures carry architecturally significant dependencies:
    #   double : Nat -> Nat  -- "double" depends on "Nat"
    # Scanning only pattern clause bodies (= ...) misses these.
    #
    # The SOURCE of an edge is the declaration the clause or signature belongs
    # to, found by scope chain in this file (INV-kagib): ``run`` in module A and
    # ``run`` in module B are both ``run`` to a repo-wide name lookup.
    decl_index = symbols_at(file_symbols)
    # This file's definitions by name, so a reference binds THIS file's ``Nat``
    # before another file's (WI-kosar); first declared wins a duplicate.
    file_by_name: dict[str, Symbol] = {}
    for declared in file_symbols:
        if declared.kind not in ("file", "module"):
            file_by_name.setdefault(declared.name, declared)
    # A signature of several names (``t f : B``) declares several symbols at
    # one position, which the position index holds one of; each is found by
    # its position AND its name.
    declared_at = {
        (s.span.start_line, s.span.start_col, s.name): s
        for s in file_symbols if s.span is not None
    }
    by_chain: dict[str, Symbol] = {}
    for node in iter_tree(tree.root_node):
        if node.type == "function":
            rhs = find_child_by_type(node, "rhs")
            lhs = find_child_by_type(node, "lhs")
            if (
                rhs is not None and lhs is not None
                and symbol_declared_by(node, decl_index) is not None
                and _is_type_signature(rhs, source)
            ):
                for name in _signature_names(lhs, source):
                    sym_name, chain = _declared_names(node, source, name)
                    sym = declared_at.get(
                        (node.start_point[0] + 1, node.start_point[1], sym_name),
                    )
                    if sym is not None:
                        by_chain.setdefault(chain, sym)

    seen_ref_pairs: set[tuple[str, str]] = set()
    for node in iter_tree(tree.root_node):
        if node.type != "function":
            continue
        rhs = find_child_by_type(node, "rhs")
        if not rhs:
            continue  # pragma: no cover
        rhs_text = node_text(rhs, source).strip()

        if rhs_text.startswith("="):
            # Pattern clause: scan RHS body for references
            enclosing_names = [_clause_name(node, source)]
            if not enclosing_names[0]:
                continue  # pragma: no cover
        elif rhs_text.startswith(":"):
            # Type signature: scan for qid references to defined types, for
            # each name it declares (``t f : B``: both depend on ``B``).
            lhs = find_child_by_type(node, "lhs")
            if not lhs:
                continue  # pragma: no cover
            enclosing_names = _signature_names(lhs, source)
            if not enclosing_names:
                continue  # pragma: no cover
        else:
            continue  # pragma: no cover - an rhs opens with = or :
        for enclosing_name in enclosing_names:
            enclosing = by_chain.get(_declared_names(node, source, enclosing_name)[1])
            if enclosing is None:
                continue

            for rhs_child in iter_tree(rhs):
                if rhs_child.type != "qid":
                    continue
                ref_name = node_text(rhs_child, source).strip()
                if not ref_name or ref_name == enclosing_name:
                    continue
                target, confidence = _reference_target(ref_name, file_by_name, resolver)
                if target is not None:
                    pair = (enclosing.id, target.id)
                    if pair not in seen_ref_pairs:
                        seen_ref_pairs.add(pair)
                        edges.append(Edge.create(
                            src=enclosing.id,
                            dst=target.id,
                            edge_type="references",
                            evidence_type="reference",
                            line=rhs_child.start_point[0] + 1,
                            origin=PASS_ID,
                            origin_run_id=run_id,
                            # ADR-0039 ruling 6: the resolver's grade interpolates in
                            # the reference band; a definition body and a type
                            # signature are graded alike, by match quality.
                            resolution_score=confidence,
                        ))

    return edges, import_aliases


class AgdaAnalyzer(TreeSitterAnalyzer):
    """Agda language analyzer on the language pack's tree-sitter-agda build."""

    lang = "agda"
    file_patterns: ClassVar[list[str]] = ["*.agda", "*.lagda", "*.lagda.md"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "agda"
    create_file_symbols = True

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract module, function, data, and record symbols from an Agda file."""
        analysis = _extract_symbols_from_file(tree, source, rel_path, run.execution_id)
        for sym in analysis.symbols:
            analysis.symbol_by_name[sym.name] = sym
        return analysis

    def get_import_aliases(
        self, tree: "tree_sitter.Tree", source: bytes,
    ) -> dict[str, str]:
        """Extract Agda import renaming aliases.

        Agda renaming syntax:
            open import Data.List renaming (map to listMap)
        """
        aliases: dict[str, str] = {}
        for node in iter_tree(tree.root_node):
            if node.type == "open":
                import_node = find_child_by_type(node, "import")
                if import_node:
                    module_name_node = find_child_by_type(import_node, "module_name")
                    if module_name_node:
                        module_name = node_text(module_name_node, source).strip()
                        directive = find_child_by_type(node, "import_directive")
                        if directive:
                            renamings = _extract_renamings(directive, source, module_name)
                            aliases.update(renamings)
        return aliases

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract import and reference edges from an Agda file."""
        edges, _aliases = _extract_edges_from_file(
            tree, source, rel_path, self.file_symbols(local_symbols),
            resolver, run.execution_id,
        )
        return edges


_analyzer = AgdaAnalyzer()


def is_agda_tree_sitter_available() -> bool:
    """Check if tree-sitter with Agda grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("agda")
def analyze_agda(repo_root: Path) -> AnalysisResult:
    """Analyze Agda files in a repository."""
    return _analyzer.analyze(repo_root)
