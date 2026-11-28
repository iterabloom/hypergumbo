# SPDX-License-Identifier: AGPL-3.0-or-later
"""Assembly language analysis pass using tree-sitter.

Extracts labels (functions), data symbols, and call edges from assembly source
files (.s, .asm, .S). Assembly is used in operating system kernels, bootloaders,
embedded systems, and performance-critical routines within larger C/C++ projects.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1: Parse all files, extract labels as symbols
2. Pass 2: Detect ``call`` instructions (only that mnemonic; ``callq``, ``bl``,
   ``blx``, ``jal`` and jumps are not read) and resolve targets against label registry

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the assembly-specific extraction
logic.

Why This Design
---------------
- TreeSitterAnalyzer eliminates ~150 lines of boilerplate
- The tree-sitter-asm grammar produces label nodes and instruction nodes
- Labels serve as both function entry points and data labels
- Call instructions reference labels by name -- simple string matching resolves them
- Two-pass allows cross-file resolution (common in multi-file assembly projects)

Assembly-Specific Considerations
-------------------------------
- Labels are the primary symbols (no function keyword in assembly)
- .global directives (which mark exported symbols in assembly) are not parsed;
  all labels are treated uniformly and none is flagged as exported.
- Call targets may be external (libc functions, syscalls)
- Indirect calls through CPU registers (e.g. `call rax`) are skipped via the
  `_REGISTER_NAMES` set, since registers aren't function names and would
  otherwise create false external call edges.
- Section context sets a label's kind: a label after ``.section .data``,
  ``.section .bss`` or ``.section .rodata`` is a variable, every other label
  a function (the file starts in ``.text``). Only the ``.section <name>`` form
  switches the section; bare ``.text`` / ``.data`` / ``.bss`` directives are
  not tracked, and subsection names such as ``.rodata.str1.1`` count as text.
- Identity (ADR-0035 §1, scheme v9; INV-punig): a local label (numeric
  ``1:``, which GAS lets a file repeat, or dotted ``.loop`` / ``.Lx``) hashes
  the global label before it (``overload_arity.nested_qualified_name``), so
  ``1:`` after ``a:`` and after ``b:`` are two identities and deleting ``a``
  with its labels moves nothing. A global label, and a local one before any
  global label, hash no owner and keep their value.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Iterator, Optional

from hypergumbo_core import resolved_by
from hypergumbo_core.own_file_first import declaration_meant, record_declaration
from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    find_child_by_type,
    iter_tree,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.cyclomatic import compute_cyclomatic_complexity
from hypergumbo_core.overload_arity import nested_qualified_name

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun
    from hypergumbo_core.symbol_resolution import NameResolver

PASS_ID = make_pass_id("asm")

# CPU register names to exclude from call targets. Indirect calls through
# registers (e.g., `call rax`) are valid assembly but create false external
# call edges since registers aren't function names. Covers x86 (eax..r15),
# ARM (r0..r15, lr, sp, pc), and common aliases.
_REGISTER_NAMES: frozenset[str] = frozenset({
    # x86-64 general purpose (64-bit)
    "rax", "rbx", "rcx", "rdx", "rsi", "rdi", "rbp", "rsp",
    "r8", "r9", "r10", "r11", "r12", "r13", "r14", "r15",
    # x86 general purpose (32-bit)
    "eax", "ebx", "ecx", "edx", "esi", "edi", "ebp", "esp",
    # x86 general purpose (16-bit)
    "ax", "bx", "cx", "dx", "si", "di", "bp", "sp",
    # ARM general purpose
    "r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7",
    # ARM aliases
    "lr", "pc", "ip", "fp",
})


def find_asm_files(repo_root: Path) -> Iterator[Path]:
    """Yield all assembly files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    yield from _analyzer._find_source_files(repo_root)


def is_asm_tree_sitter_available() -> bool:
    """Check if tree-sitter with asm grammar is available."""
    return _analyzer._check_grammar_available()


def _determine_label_kind(current_section: str) -> str:
    """Determine label kind based on current section.

    Labels in .text are functions; labels in .data/.bss/.rodata are variables.
    Default to function for unknown sections.
    """
    if current_section in (".data", ".bss", ".rodata"):
        return "variable"
    return "function"


def _is_local_label(name: str) -> bool:
    """A label scoped to the global label before it: a GAS numeric label
    (``1:``, referenced as ``1b`` / ``1f``, repeatable at will) or a dotted
    one (a NASM ``.loop`` local label; a GAS ``.L`` local symbol)."""
    return name.isdigit() or name.startswith(".")


def _find_enclosing_label(
    line: int, file_labels: list[tuple[int, Symbol]]
) -> Optional[Symbol]:
    """Find the most recent label before the given line.

    Assembly doesn't have explicit function boundaries -- a label's scope
    extends until the next label. So the enclosing function for a call
    instruction at line N is the last label defined before line N.
    """
    result = None
    for label_line, sym in file_labels:
        if label_line <= line:
            result = sym
        else:
            break
    return result


# ---------------------------------------------------------------------------
# AsmAnalyzer: TreeSitterAnalyzer subclass
# ---------------------------------------------------------------------------


class AsmAnalyzer(TreeSitterAnalyzer):
    """Assembly language analyzer using tree-sitter-language-pack."""

    lang = "asm"
    file_patterns: ClassVar[list[str]] = ["*.s", "*.asm", "*.S"]
    language_pack_name = "asm"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract labels from an assembly file, tracking section context."""
        analysis = FileAnalysis()
        current_section = ".text"
        # WI-bokab (v7): file-identity anchor for this file's labels. ``rel_path``
        # is the repo-relative path. Folded into compute_stable_id's containing slot
        # so same-named labels in different files hash distinctly (tree-sitter
        # analyzers leave containing_stable_id empty and carry scope only in
        # qualified_name). Additive — this analyzer passes no containing today.
        file_stable_id = self._file_anchor(rel_path)
        # The last non-local label seen: the owner of the local labels after it.
        owner: Optional[str] = None

        for node in iter_tree(tree.root_node):
            # Track section changes
            if node.type == "meta":
                meta_ident = find_child_by_type(node, "meta_ident")
                if meta_ident:
                    directive = node_text(meta_ident, source)
                    if directive == ".section":
                        ident = find_child_by_type(node, "ident")
                        if ident:
                            section_name = node_text(ident, source)
                            current_section = section_name

            # Extract labels
            elif node.type == "label":
                ident = find_child_by_type(node, "ident")
                if ident:
                    label_name = node_text(ident, source)
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    kind = _determine_label_kind(current_section)
                    local = _is_local_label(label_name)
                    owners = (owner,) if local and owner is not None else ()
                    if not local:
                        owner = label_name

                    sym = Symbol(
                        id=make_symbol_id("asm", rel_path, start_line, end_line, label_name, kind),
                        name=label_name,
                        kind=kind,
                        language="asm",
                        path=rel_path,
                        span=Span(
                            start_line=start_line,
                            start_col=node.start_point[1],
                            end_line=end_line,
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        stable_id=self.compute_stable_id(
                            node, kind=kind, name=label_name,
                            qualified_name=nested_qualified_name(owners, label_name),
                            file_stable_id=file_stable_id,
                        ),
                        # INV-loguk: degenerate grammar -> base CC=1 for callable
                        # (function-kind) labels; data/bss labels stay None.
                        cyclomatic_complexity=(
                            compute_cyclomatic_complexity(node, "asm")
                            if kind == "function" else None
                        ),
                        line_span=(end_line - start_line + 1) if kind == "function" else None,
                    )
                    analysis.symbols.append(sym)
                    analysis.node_for_symbol[sym.id] = node
                    if kind == "function":
                        analysis.symbol_by_name[label_name] = sym

        return analysis

    def register_symbol(self, symbol: Symbol, global_symbols: dict[str, Any]) -> None:
        """Register a label under its name, remembering which file defines
        it: two files that each define a local ``helper`` are not one label
        (``core.own_file_first``). A file that defines one name twice does so
        under two functions (NASM's ``.loop`` belongs to the label above
        it), and the later one does not replace the earlier."""
        record_declaration(global_symbols, symbol.name, symbol, later_in_file_replaces=False)

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Any],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Extract call edges from assembly instructions."""
        edges: list[Edge] = []

        # Build file_labels list from global_symbols filtered to this rel_path
        # (by id: the registry holds a declaration under more than one key)
        file_labels: list[tuple[int, Symbol]] = sorted(
            {s.id: (s.span.start_line, s) for s in global_symbols.values()
             if isinstance(s, Symbol) and s.path == rel_path
             and s.kind == "function" and s.span is not None}.values(),
            key=lambda x: x[0],
        )

        for node in iter_tree(tree.root_node):
            if node.type != "instruction":
                continue

            # Check if this is a call instruction
            word_node = find_child_by_type(node, "word")
            if not word_node:
                continue  # pragma: no cover - defensive against unusual AST shape
            opcode = node_text(word_node, source).lower()
            if opcode != "call":
                continue

            # Get call target
            target_node = find_child_by_type(node, "ident")
            if not target_node:
                continue  # pragma: no cover - defensive
            target_name = node_text(target_node, source)

            # Skip register names — indirect calls through registers are
            # valid assembly but don't represent named function calls
            if target_name.lower() in _REGISTER_NAMES:
                continue

            # Find enclosing label (function) for this call instruction
            call_line = node.start_point[0] + 1
            caller = _find_enclosing_label(call_line, file_labels)
            if not caller:
                continue  # pragma: no cover - defensive

            # Resolve call target: this file's label of that name; else the
            # one other file's (``name``: no ``global`` / ``extern`` directive
            # is read, so nothing scopes it); a label SEVERAL files define and
            # this one does not is unresolved (``core.own_file_first``).
            # A local label (``.loop``, ``1:``) is not visible outside its
            # file, and inside it belongs to one function: one this file
            # defines twice is settled by the enclosing function, which is
            # not modelled (``cglobal`` is a macro, not a label), so it is
            # unresolved.
            target_sym, _declared = declaration_meant(global_symbols, target_name, rel_path)
            if target_sym is not None and (
                target_sym.path == rel_path or not _is_local_label(target_name)
            ):
                edges.append(Edge.create(
                    src=caller.id,
                    dst=target_sym.id,
                    edge_type="calls",
                    evidence_type="ast_call",
                    line=call_line,
                    confidence=0.85,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    resolved_by=(
                        resolved_by.SAME_FILE if target_sym.path == rel_path
                        else resolved_by.NAME
                    ),
                ))
            else:
                edges.append(make_unresolved_edge(
                    "asm", caller.id, target_name,
                    call_line, PASS_ID, run.execution_id,
                ))

        return edges


_analyzer = AsmAnalyzer()


@register_analyzer("asm")
def analyze_asm(repo_root: Path) -> AnalysisResult:
    """Analyze assembly language files in a repository."""
    return _analyzer.analyze(repo_root)
