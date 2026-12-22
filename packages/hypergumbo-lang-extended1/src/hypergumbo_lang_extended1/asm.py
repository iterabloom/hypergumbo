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
- Call instructions reference labels by name, resolved own file first
  (``core.own_file_first``): a local label of the calling function
  (``_owned_local_label``), else this file's label of that name, else the
  one label of that name in another file; a name several other files
  define and this one does not stays unresolved
- Two-pass allows cross-file resolution (common in multi-file assembly
  projects); a local label (``.Lx``, ``.loop1``) never binds to another
  file's

Assembly-Specific Considerations
-------------------------------
- Labels are the primary symbols (no function keyword in assembly)
- Export directives (NASM ``global``, GAS ``.globl`` / ``.global``, x86inc's
  ``cglobal``) mark the labels of this file they name ``is_exported`` (public
  API; the dead-code view seeds it), never a hashed input. ``extern`` and a
  label no directive names leave the field unobserved (``None``): a project
  macro may export it (``_exported_names``).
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
- Functions opened by a macro (decision C6, WI-nuhor-kozas, stable-id scheme
  v21): x86inc.asm's ``cglobal name, ...`` line (ffmpeg, dav1d, x264) is a
  function symbol named as x86inc names it, with the cpu suffix of the
  ``INIT_XMM sse2`` line before it (``name_sse2``; ``_CPU_SUFFIX_MACROS``),
  and it owns the local labels after it,
  as a global label does. That macro only. A call's caller is the function
  it is written in (the last non-local label or ``cglobal``), not the
  nearest local label, and ``call .x`` binds the ``.x`` of that function
  (``call f.x`` the ``.x`` of ``f``), read from the file's own labels
  (``_labels``, one walk for both passes).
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


#: The macro line that opens a function (decision C6, WI-nuhor-kozas):
#: x86inc.asm's ``cglobal name, ...`` (ffmpeg, dav1d, x264). That macro only;
#: x86inc defines it in lower case, and NASM macros are case-sensitive.
_FUNCTION_MACRO = "cglobal"


#: x86inc's lines that set the cpu suffix ``cglobal`` appends: ``INIT_XMM
#: sse2`` makes the next ``cglobal foo`` the function ``foo_sse2``
#: (``INIT_CPUFLAGS`` joins its flags with ``_``; no flag, no suffix). One file
#: builds a function once per cpu (``INIT_XMM sse2`` / ``INIT_YMM avx2``), so
#: without the suffix the two would be one name.
_CPU_SUFFIX_MACROS = frozenset({
    "INIT_MMX", "INIT_XMM", "INIT_YMM", "INIT_ZMM", "INIT_CPUFLAGS",
})


def _macro_operands(node: "tree_sitter.Node", source: bytes) -> Optional[tuple[str, list[str]]]:
    """``(macro word, comma-separated operand texts)`` of an instruction line
    (or a ``meta`` directive line: ``.globl a, b``, its word the directive).

    Read as text after the word: the grammar reads ``bar_%1`` as two operands
    and wraps commas of a macro's parameter list in ``ERROR`` nodes."""
    word = find_child_by_type(node, "word") or find_child_by_type(node, "meta_ident")
    if word is None:
        return None  # pragma: no cover - the grammar gives an instruction its word
    operands = source[word.end_byte:node.end_byte].decode("utf-8", errors="replace")
    return node_text(word, source), [part.strip() for part in operands.split(",")]


def _function_macro_name(
    node: "tree_sitter.Node", source: bytes, cpu_suffix: str = "",
) -> Optional[str]:
    """The function a ``cglobal`` line opens (``foo``, ``pred_%1`` inside a
    ``%macro``), with the cpu suffix in force (``foo_sse2``; see
    :data:`_CPU_SUFFIX_MACROS`), or None for any other instruction."""
    read = _macro_operands(node, source)
    if read is None or read[0] != _FUNCTION_MACRO or not read[1][0]:
        return None
    return read[1][0] + cpu_suffix


def _cpu_suffix(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The suffix an ``INIT_*`` line sets (``_sse2``, ``_avx2_fma3``, ``""``
    for none), or None when the line is no such macro."""
    read = _macro_operands(node, source)
    if read is None or read[0] not in _CPU_SUFFIX_MACROS:
        return None
    flags = [flag for flag in read[1] if flag]
    return "_" + "_".join(flags) if flags else ""


def _find_enclosing_label(
    line: int, file_labels: list[tuple[int, Symbol]]
) -> Optional[Symbol]:
    """The function a call at *line* is written in.

    Assembly doesn't have explicit function boundaries -- a label's scope
    extends until the next label. The function is the last NON-LOCAL label
    (or ``cglobal`` line) at or above the line: a local label (``.loop``,
    ``1:``) is a place inside a function, not the caller (WI-nuhor-kozas).
    Before any non-local label, the last label of any kind, as before.
    """
    result = None
    function = None
    for label_line, sym in file_labels:
        if label_line <= line:
            result = sym
            if not _is_local_label(sym.name):
                function = sym
        else:
            break
    return function or result


#: Directives that make a label linkable from other object files: NASM's
#: ``global`` (case-insensitive, as NASM's directives are), GAS's ``.globl`` /
#: ``.global``. x86inc's ``cglobal`` expands to ``global name`` then ``name:``
#: (x86inc.asm:820-848), so a cglobal function is exported too (``_labels``).
#: ``extern`` imports and exports nothing.
_EXPORT_DIRECTIVES = frozenset({"global", ".globl", ".global"})


def _exported_names(tree: "tree_sitter.Tree", source: bytes) -> frozenset[str]:
    """The names this file's export directives list.

    Each operand of ``global a, b:function hidden`` / ``.globl a`` up to a
    ``:`` (NASM's symbol type and visibility) or a space. A name the file
    does not define as a label is marked nowhere: the caller only looks up
    the labels it emits. (WI-nuhor-kozas)
    """
    names: set[str] = set()
    for node in iter_tree(tree.root_node):
        if node.type not in ("instruction", "meta"):
            continue
        read = _macro_operands(node, source)
        if read is None or read[0].lower() not in _EXPORT_DIRECTIVES:
            continue
        for operand in read[1]:
            name = operand.split(":", 1)[0].strip()
            if name:
                names.add(name.split()[0])
    return frozenset(names)


def _labels(
    tree: "tree_sitter.Tree", source: bytes,
) -> Iterator[tuple["tree_sitter.Node", str, str, Optional[str]]]:
    """``(node, name, kind, owner)`` of each label of a file, in source order.

    ONE WALK for both passes: the symbol pass mints a symbol from each, the
    edge pass keys each local label by its owner (:func:`_local_labels_by_owner`),
    so the two cannot disagree on which function owns ``.loop``. A label is a
    ``label`` node or a ``cglobal`` line (:func:`_function_macro_name`). The
    owner of a local label is the last non-local label or ``cglobal`` function
    above it (None before any, and for a non-local label). The kind follows the
    section (:func:`_determine_label_kind`).
    """
    current_section = ".text"
    owner: Optional[str] = None
    cpu_suffix = ""
    for node in iter_tree(tree.root_node):
        # Track section changes
        if node.type == "meta":
            meta_ident = find_child_by_type(node, "meta_ident")
            if meta_ident and node_text(meta_ident, source) == ".section":
                ident = find_child_by_type(node, "ident")
                if ident:
                    current_section = node_text(ident, source)
            continue
        if node.type == "label":
            ident = find_child_by_type(node, "ident")
            name = node_text(ident, source) if ident else None
        elif node.type == "instruction":
            suffix = _cpu_suffix(node, source)
            if suffix is not None:
                cpu_suffix = suffix
                continue
            name = _function_macro_name(node, source, cpu_suffix)
        else:
            continue
        if not name:
            continue
        local = _is_local_label(name)
        yield node, name, _determine_label_kind(current_section), owner if local else None
        if not local:
            owner = name


#: Where a label is: ``(start line, end line, name, kind)``, the parts of its
#: node id (``make_symbol_id``).
_LabelAt = tuple[int, int, str, str]


def _local_labels_by_owner(
    tree: "tree_sitter.Tree", source: bytes,
) -> dict[tuple[str, str], _LabelAt]:
    """``(owner, local label) -> where the label is`` for one file: NASM's
    ``.loop`` belongs to the non-local label or ``cglobal`` function above
    it, so a call to ``.loop`` means that function's (and ``f.loop`` names
    ``f``'s). Read from the file itself, not the run's registry, which keeps
    one declaration per name and file. The first of a pair one function
    defines twice is kept."""
    owned: dict[tuple[str, str], _LabelAt] = {}
    for node, name, kind, owner in _labels(tree, source):
        if owner is not None:
            owned.setdefault(
                (owner, name),
                (node.start_point[0] + 1, node.end_point[0] + 1, name, kind),
            )
    return owned


# ---------------------------------------------------------------------------
# AsmAnalyzer: TreeSitterAnalyzer subclass
# ---------------------------------------------------------------------------


class AsmAnalyzer(TreeSitterAnalyzer):
    """Assembly language analyzer using tree-sitter-language-pack."""

    lang = "asm"
    file_patterns: ClassVar[list[str]] = ["*.s", "*.asm", "*.S"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "asm"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract labels from an assembly file, tracking section context."""
        analysis = FileAnalysis()
        # WI-bokab (v7): file-identity anchor for this file's labels. ``rel_path``
        # is the repo-relative path. Folded into compute_stable_id's containing slot
        # so same-named labels in different files hash distinctly (tree-sitter
        # analyzers leave containing_stable_id empty and carry scope only in
        # qualified_name). Additive — this analyzer passes no containing today.
        file_stable_id = self._file_anchor(rel_path)
        exported = _exported_names(tree, source)

        for node, label_name, kind, owner in _labels(tree, source):
            start_line = node.start_point[0] + 1
            end_line = node.end_point[0] + 1
            owners = (owner,) if owner is not None else ()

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
                # An export directive (or a ``cglobal`` line, whose expansion
                # is one) makes the label linkable: public API, a seed of the
                # dead-code view. Not a stable-id input (the id above reads
                # kind, name and owner only). No directive is no observation
                # (INV-kubup): a project macro may export it.
                is_exported=(
                    True if node.type == "instruction" or label_name in exported
                    else None
                ),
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
        owned_labels = _local_labels_by_owner(tree, source)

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
            # scopes resolution; ``global`` only sets ``is_exported``); a
            # label SEVERAL files define and
            # this one does not is unresolved (``core.own_file_first``).
            # A local label (``.loop``, ``1:``) is not visible outside its
            # file, and inside it belongs to one function: the function the
            # call is written in (``f.loop`` names ``f``'s), bound above
            # (``_owned_local_label``). One that function does not own and
            # this file defines twice stays unresolved.
            owned = _owned_local_label(owned_labels, caller, target_name)
            if owned is not None:
                edges.append(Edge.create(
                    src=caller.id,
                    dst=make_symbol_id("asm", rel_path, *owned),
                    edge_type="calls",
                    evidence_type="ast_call",
                    line=call_line,
                    confidence=0.85,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    resolved_by=resolved_by.SAME_FILE,
                ))
                continue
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


def _owned_local_label(
    owned: dict[tuple[str, str], _LabelAt], caller: Symbol, target: str,
) -> Optional[_LabelAt]:
    """The local label a call names, by NASM's rule: ``.x`` is the ``.x`` of
    the function the call is written in, ``f.x`` the ``.x`` of ``f``.
    None when the call names no local label of this file so owned."""
    if _is_local_label(target):
        return owned.get((caller.name, target))
    head, dot, tail = target.partition(".")
    return owned.get((head, f".{tail}")) if dot and head and tail else None


_analyzer = AsmAnalyzer()


@register_analyzer("asm")
def analyze_asm(repo_root: Path) -> AnalysisResult:
    """Analyze assembly language files in a repository."""
    return _analyzer.analyze(repo_root)
