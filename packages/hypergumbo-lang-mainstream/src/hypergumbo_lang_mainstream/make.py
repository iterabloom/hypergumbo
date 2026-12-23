# SPDX-License-Identifier: AGPL-3.0-or-later
"""Makefile analysis pass using tree-sitter-make.

This analyzer uses tree-sitter to parse Makefiles and extract:
- Variable definitions
- Target rules (explicit and pattern rules)
- Prerequisites (dependencies)
- Include directives (companion ``includes`` Edge per ADR-0027 Cluster E
  sub-case (b) / audit-findings 0010 / WI-kunag — no per-include Symbol).
  The edge ends on the included file's node when the tree holds it, looked
  up from the Makefile's directory and each one above it (make reads a
  relative name from the directory it runs in, the Makefile's own or, for a
  fragment, the including Makefile's; ``search_path_candidates``), else on
  the ``make_module_import_dst`` stand-in for the name as written
- Define blocks (functions/macros)
- ``$(call name,...)`` as a ``calls`` edge to the ``define`` (or the
  variable, whatever its assignment operator) it expands

If tree-sitter-make is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
Uses the TreeSitterAnalyzer base class with a custom ``analyze`` override:
prerequisites and calls are resolved only once every file's targets,
defines and variables are known (collect-then-resolve, WI-dijof).

1. Check if tree-sitter-make is available
2. If not available, return skipped result (not an error)
3. Pass 1, per file: targets, variables, defines and include edges; the
   prerequisites, ``include`` names and the parse are kept for pass 2
4. Pass 2: each file's SCOPE is itself, what it includes (transitively) and
   what the makefiles that include it see (GNU make manual, "Including
   Other Makefiles": make suspends reading the current makefile and reads
   the included ones before continuing). A prerequisite is looked up, exact
   case, among the TARGETS of its scope (not its variables or defines).
   Exact case for targets is this analyzer's choice: the manual states
   case-sensitivity for VARIABLE names ("Names of Variables") and says
   nothing of target-name case (a target is a file name, whose case the
   file system decides). One target is the
   ``depends_on`` dst at 0.90; several (a target two rules declare, as in
   both branches of an ``ifeq``) are not chosen unless one is in the
   prerequisite's own file; otherwise the dst is a dangling
   ``makefile:<prereq>:0-0:<prereq>:target`` edge at 0.70, the prerequisite
   filling both the path slot and the (sanitized) name slot (a file on disk
   or a target no file of the scope declares). Another Makefile's target of
   the name is not in scope. ``$``-variable prerequisites are skipped, not
   resolved.
5. ``$(call name,...)`` (manual, "The call Function": it expands the
   variable ``name``, a ``define`` or a ``name = ...``) is looked up, exact
   case ("Names of Variables": "Variable names are case-sensitive"), among
   the defines and variables of the call's scope through a
   ``NameResolver`` over a ``HolderRegistry``: one is a ``calls`` edge
   (``same_file`` for the call's own file's, ``import`` for one an include
   makes visible); several (a ``define`` and a ``name = ...`` of one name in
   two files) are a tie the own file settles, else unresolved, as is a name
   only files outside the scope declare; a name no file declares (the
   environment's, the command line's) makes no edge, nor does the name of
   a built-in function, which ``call`` always invokes "even if a make
   variable by that name also exists" (same section;
   ``MAKE_BUILTIN_FUNCTIONS``), and a computed name
   (``$(call $(F),x)``) is not read. The caller is each target of the
   enclosing rule (its recipe runs for each), the enclosing ``define``,
   else the file's node (a variable's value, a file-level ``$(eval ...)``).
   A recipe or a value is read through the grammar's ``function_call``
   nodes; a ``define`` body is raw text to the grammar and is read with a
   pattern for ``$(call name`` / ``$$(call name``.

Dot-prefixed targets (``.PHONY``, ``.SUFFIXES``) are emitted with kind
``special_target`` rather than dropped. A variable assigned more than once
in a file (``VAR := x`` then ``VAR += y``) yields one symbol, at its first
definition (names compared case-insensitively).

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Uses tree-sitter-make package for grammar
- Two passes, so a prerequisite naming a target defined later in the
  Makefile (the conventional ``all:`` at the top) resolves
- Build-system-specific: targets, prerequisites, variables are first-class
- Identity (ADR-0035, WI-tusad): targets, pattern rules, special targets and
  ``define`` blocks mint ``overload_arity.scoped_stable_id`` with the
  enclosing conditionals as the scope chain (``ifeq (...)``, then ``else``
  for the alternative branch; see :func:`_conditional_label`). The same
  target defined in both branches of an ``ifeq`` is two symbols that the
  floor key ``(kind, path, name)`` nulled. Repeated ``.PHONY:`` lines in one
  branch remain a same-scope tie, ordered by the per-file split pass.
  Variables keep the backstop's ``variable`` table formula.
"""
from __future__ import annotations

import hashlib
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Iterator, Optional

from hypergumbo_core import resolved_by
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    ancestor_labels,
    file_outcome,
    files_in_workers,
    iter_tree,
    make_file_id,
    make_module_import_dst,
    make_symbol_id,
    make_unresolved_edge,
    node_text,
    sanitize_id_name_segment,
    TreeSitterAnalyzer,
)
from hypergumbo_core.analyze.edge_target import in_tree_file_id, search_path_candidates
from hypergumbo_core.symbol_resolution import MATCH_EXACT, HolderRegistry, NameResolver
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import scoped_stable_id
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("make")


def find_make_files(repo_root: Path) -> Iterator[Path]:
    """Yield all Makefile files in the repository."""
    yield from find_files(repo_root, ["Makefile", "makefile", "*.mk", "GNUmakefile"])


def is_make_tree_sitter_available() -> bool:
    """Check if tree-sitter with Make grammar is available."""
    return _analyzer._check_grammar_available()


def _make_edge_id(src: str, dst: str, edge_type: str) -> str:
    """Generate deterministic edge ID."""
    content = f"{edge_type}:{src}:{dst}"
    return f"edge:sha256:{hashlib.sha256(content.encode()).hexdigest()[:16]}"


def _get_target_names(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Extract target names from a targets node."""
    targets = []
    for child in node.children:
        if child.type == "word":
            targets.append(node_text(child, source))
    return targets


def _get_prerequisites(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Extract prerequisite names from a prerequisites node."""
    prereqs = []
    for child in node.children:
        if child.type == "word":
            prereqs.append(node_text(child, source))
        elif child.type == "variable_reference":
            # Include variable reference as a dependency marker
            prereqs.append(node_text(child, source))
    return prereqs


def _get_variable_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract variable name from a variable_assignment node."""
    for child in node.children:
        if child.type == "word":
            return node_text(child, source)
    return None  # pragma: no cover


def _get_define_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract function/macro name from a define_directive node."""
    for child in node.children:
        if child.type == "word":
            return node_text(child, source)
    return None  # pragma: no cover


def _get_include_files(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Extract included file names from an include_directive node."""
    files = []
    for child in node.children:
        if child.type == "list":
            for subchild in child.children:
                if subchild.type == "word":
                    files.append(node_text(subchild, source))
    return files


def _conditional_label(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The scope a conditional opens, for a stable_id scope chain.

    A ``conditional`` is labelled by its opening directive's first line
    (``ifeq ($(OS),Windows_NT)``, whitespace collapsed); its ``else_directive``
    adds ``else`` (or its own first line for ``else ifeq ...``), so the two
    branches of one conditional are two scopes.
    """
    if node.type == "conditional" and node.children:
        return " ".join(node_text(node.children[0], source).split("\n")[0].split())
    if node.type == "else_directive":
        return " ".join(node_text(node, source).split("\n")[0].split())
    return None


@dataclass
class _MakeFile:
    """One file's facts for pass 2: its symbols, prerequisites and includes.

    Its tree goes only as far as the process that parsed it: a forked worker
    sends the rest back (``root`` is then ``None``), and pass 2 parses the
    file again where it needs the tree (``_make_root``)."""

    rel_path: str
    source: bytes
    root: "Optional[tree_sitter.Node]"
    symbols: list[Symbol] = field(default_factory=list)
    #: ``(target symbol, prerequisite as written, line)``.
    prerequisites: list[tuple[Symbol, str, int]] = field(default_factory=list)
    #: ``include`` names as written.
    includes: list[str] = field(default_factory=list)

    def __getstate__(self) -> dict[str, Any]:
        return {**self.__dict__, "root": None}


@dataclass
class _MakeRead:
    """What pass 1 of one file gives the run, in the order the run adds it:
    whether the file was parsed (``counted``, which counts it as analysed),
    the ``includes`` edges it made (kept though a later step raised, as the
    run's own list kept them), and its facts, or the exception's type and
    message when a step raised."""

    counted: bool = False
    edges: list[Edge] = field(default_factory=list)
    info: Optional[_MakeFile] = None
    error: Optional[tuple[str, str]] = None


def _make_root(info: _MakeFile, parser: "tree_sitter.Parser") -> "tree_sitter.Node":
    """``info``'s tree, parsed again from its bytes when it came from a
    forked worker without it: the same bytes, the same tree."""
    if info.root is None:
        info.root = parser.parse(info.source).root_node
    return info.root


def _process_make_tree(
    root: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    symbols: list[Symbol],
    edges: list[Edge],
    info: _MakeFile,
    *,
    run_id: str,
    abs_path: Path,
) -> None:
    """Process Makefile AST tree: symbols and include edges (pass 1).

    Prerequisites and include names are collected into ``info``; they are
    resolved once every file's targets are known (pass 2, WI-dijof).

    Args:
        root: Root tree-sitter node to process
        source: Source file bytes
        rel_path: Relative path to file
        abs_path: The file on disk (with ``rel_path``, the repository root
            the include lookup needs)
        symbols: List to append symbols to
        edges: List to append edges to
        info: The file's facts for pass 2
    """
    # Track seen variable names in this file to dedupe (e.g., ASFLAGS := ... / ASFLAGS += ...)
    seen_variables: set[str] = set()

    for node in iter_tree(root):
        if node.type == "variable_assignment":
            var_name = _get_variable_name(node, source)
            if var_name:
                # Skip duplicate variable definitions (e.g., VAR := x / VAR += y)
                # Only emit a symbol for the first definition
                var_key = var_name.lower()
                if var_key in seen_variables:
                    continue
                seen_variables.add(var_key)

                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("makefile", rel_path, start_line, end_line, var_name, "variable")

                sym = Symbol(
                    id=symbol_id,
                    stable_id=None,
                    shape_id=None,
                    # ADR-0032: canonical_name dropped (was redundant with name=).
                    fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                    kind="variable",
                    name=var_name,
                    path=rel_path,
                    language="makefile",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                symbols.append(sym)

        elif node.type == "rule":
            # Extract targets and prerequisites
            targets_node = None
            prereqs_node = None

            for child in node.children:
                if child.type == "targets":
                    targets_node = child
                elif child.type == "prerequisites":
                    prereqs_node = child

            if targets_node:
                target_names = _get_target_names(targets_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                # Determine if this is a pattern rule
                is_pattern = any("%" in t for t in target_names)
                kind = "pattern_rule" if is_pattern else "target"

                # A target named twice in one header is one target (``a a: b``);
                # one symbol per word gave two nodes under one id (WI-supar).
                for target_name in dict.fromkeys(target_names):
                    # Mark special targets like .PHONY (emitted, not skipped)
                    if target_name.startswith("."):
                        kind = "special_target"

                    symbol_id = make_symbol_id("makefile", rel_path, start_line, end_line, target_name, kind)

                    sym = Symbol(
                        id=symbol_id,
                        stable_id=scoped_stable_id(
                            kind=kind, lang="makefile", path=rel_path, name=target_name,
                            scope=ancestor_labels(
                                node, lambda n: _conditional_label(n, source),
                            ),
                        ),
                        shape_id=None,
                        # ADR-0032: canonical_name dropped (was redundant with name=).
                        fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                        kind=kind,
                        name=target_name,
                        path=rel_path,
                        language="makefile",
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                    symbols.append(sym)

                    # Prerequisites are resolved in pass 2, when every
                    # target of the run is known. Variable references are
                    # skipped (not evaluated).
                    if prereqs_node:
                        info.prerequisites.extend(
                            (sym, prereq, start_line)
                            for prereq in _get_prerequisites(prereqs_node, source)
                            if not prereq.startswith("$")
                        )

        elif node.type == "define_directive":
            define_name = _get_define_name(node, source)
            if define_name:
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("makefile", rel_path, start_line, end_line, define_name, "function")

                sym = Symbol(
                    id=symbol_id,
                    stable_id=scoped_stable_id(
                        kind="function", lang="makefile", path=rel_path,
                        name=define_name,
                        scope=ancestor_labels(
                            node, lambda n: _conditional_label(n, source),
                        ),
                    ),
                    shape_id=None,
                    # ADR-0032: canonical_name dropped (was redundant with name=).
                    fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                    kind="function",
                    name=define_name,
                    path=rel_path,
                    language="makefile",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                symbols.append(sym)

        elif node.type == "include_directive":
            include_files = _get_include_files(node, source)
            info.includes.extend(include_files)
            start_line = node.start_point[0] + 1

            # ADR-0027 Cluster E sub-case (b) shape 3 (audit-findings 0010,
            # WI-kunag): drop the per-include Symbol and emit a companion
            # `includes` Edge so the file-inclusion relationship keeps
            # representation. ``src`` is the makefile file id; ``dst`` is
            # the included file's node when the tree holds it, else the
            # stand-in for the name as written (a generated or system file).
            for include_file in include_files:
                found = in_tree_file_id(
                    abs_path, rel_path, search_path_candidates(rel_path, include_file),
                    own_lang="makefile", own_suffixes=("GNUmakefile",),
                )
                edges.append(Edge.create(
                    src=make_file_id("makefile", rel_path),
                    dst=found or make_module_import_dst("makefile", include_file),
                    edge_type="includes",
                    line=start_line,
                    is_resolved=found is not None,
                    origin=PASS_ID,
                    evidence_type="include",
                    meta={"include_file": include_file},
                    origin_run_id=run_id,
                ))


#: ``$(call name`` / ``${call name`` (``$$`` when escaped) in a ``define``
#: body, which the grammar keeps as raw text.
_RAW_CALL = re.compile(r"\$\$?[({]call\s+([^,)}\s]+)")
#: GNU make's built-in function names: the summary in the manual's Quick
#: Reference, node "Makefile Functions" ("Here is a summary of the built-in
#: functions"), plus ``guile`` (node "Guile Function", present when make is
#: built with GNU Guile). ``$(call <one of these>,...)`` invokes the built-in
#: "even if a make variable by that name also exists" (node "Call
#: Function"), so it is never a call of the repository's variable.
MAKE_BUILTIN_FUNCTIONS: frozenset[str] = frozenset({
    "abspath", "addprefix", "addsuffix", "and", "basename", "call", "dir",
    "error", "eval", "file", "filter", "filter-out", "findstring",
    "firstword", "flavor", "foreach", "guile", "if", "info", "intcmp",
    "join", "lastword", "let", "notdir", "or", "origin", "patsubst",
    "realpath", "shell", "sort", "strip", "subst", "suffix", "value",
    "warning", "wildcard", "word", "wordlist", "words",
})
#: Symbol kinds a rule's targets take.
_RULE_KINDS = ("target", "pattern_rule", "special_target")


def _closure(start: str, links: dict[str, set[str]]) -> set[str]:
    """``start`` and every file reachable from it through ``links``."""
    seen = {start}
    todo = [start]
    while todo:
        for nxt in links.get(todo.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen


def _make_scopes(files: dict[str, _MakeFile]) -> dict[str, set[str]]:
    """The files whose targets and variables each file's rules see.

    GNU make reads an included file as part of the makefile that includes it
    (manual, "Including Other Makefiles"), so a Makefile sees what it
    includes, transitively, and an included fragment sees everything the
    makefiles that include it see. An include is the file of the run that
    the ``includes`` edge names (``search_path_candidates``); one this run
    does not hold, or a name with a variable, adds nothing.
    """
    names = set(files)
    downs: dict[str, set[str]] = {}
    ups: dict[str, set[str]] = {}
    for rel, info in files.items():
        for written in info.includes:
            target = next((
                posixpath.normpath(c) for c in search_path_candidates(rel, written)
                if posixpath.normpath(c) in names
            ), None)
            if target is not None:
                downs.setdefault(rel, set()).add(target)
                ups.setdefault(target, set()).add(rel)
    return {
        rel: {seen for u in _closure(rel, ups) for seen in _closure(u, downs)}
        for rel in files
    }


def _make_dependency_edges(
    info: _MakeFile, visible: set[str], targets: NameResolver, run_id: str,
) -> list[Edge]:
    """One ``depends_on`` edge per prerequisite (WI-dijof).

    The prerequisite is looked up, exact case, among the TARGETS (not the
    variables or defines) of the files ``visible`` holds: one is the dst at
    0.90; several (a target two rules declare) are not chosen, unless one is
    in the prerequisite's own file. Otherwise the dst is the dangling
    ``makefile:<prereq>:0-0:<prereq>:target`` at 0.70: a file on disk, a
    target no visible file declares. A 5-slot id (WI-bufar-pokam).
    """
    edges: list[Edge] = []
    for target, prereq, line in info.prerequisites:
        found = targets.lookup(
            prereq, allow_suffix=False, caller_path=info.rel_path,
            admit=lambda s: s.path in visible,
        )
        if found.symbol is not None:
            dst_id: str = found.symbol.id
            confidence = 0.90
        else:
            dst_id = make_symbol_id(
                "makefile", prereq, 0, 0, sanitize_id_name_segment(prereq), "target",
            )
            confidence = 0.70
        edges.append(Edge.create(
            src=target.id,
            dst=dst_id,
            edge_type="depends_on",
            line=line,
            confidence=confidence,
            origin=PASS_ID,
            evidence_type="make_prerequisite",
            origin_run_id=run_id,
        ))
    return edges


def _make_call_sites(info: _MakeFile) -> Iterator[tuple[str, int, "tree_sitter.Node"]]:
    """``(name, line, node)`` per ``$(call name,...)``; ``node`` is where it sits.

    A recipe, a variable's value or a file-level ``$(eval ...)`` is a
    ``function_call`` node; a ``define`` body is raw text, read with
    ``_RAW_CALL``. A computed name (``$(call $(F),x)``) is not read.
    """
    assert info.root is not None, "edges_of parses it again first (_make_root)"
    for node in iter_tree(info.root):
        if node.type == "function_call" and any(c.type == "call" for c in node.children):
            args = next(c for c in node.children if c.type == "arguments")
            name = node_text(args, info.source).split(",", 1)[0].strip()
            if name and "$" not in name:
                yield name, node.start_point[0] + 1, node
        elif node.type == "raw_text" and node.parent is not None and node.parent.type == "define_directive":
            text = node_text(node, info.source)
            for match in _RAW_CALL.finditer(text):
                if "$" not in match.group(1):
                    line = node.start_point[0] + text[:match.start()].count("\n") + 1
                    yield match.group(1), line, node


def _make_callers(node: "tree_sitter.Node", info: _MakeFile) -> list[Optional[Symbol]]:
    """The symbols a call at ``node`` runs for: the targets of the enclosing
    rule (its recipe runs for each), the enclosing ``define``, else ``[None]``
    (the file)."""
    current: Optional["tree_sitter.Node"] = node
    while current is not None:
        if current.type in ("rule", "define_directive"):
            kinds = _RULE_KINDS if current.type == "rule" else ("function",)
            start = (current.start_point[0] + 1, current.start_point[1])
            return [
                s for s in info.symbols if s.kind in kinds and s.span is not None
                and (s.span.start_line, s.span.start_col) == start
            ]
        current = current.parent
    return [None]


def _make_call_edges(
    info: _MakeFile, visible: set[str], functions: NameResolver, run_id: str,
) -> list[Edge]:
    """A ``calls`` edge per ``$(call name,...)`` naming a variable of the run.

    ``name`` is looked up, exact case, among the defines and variables of
    the files ``visible`` holds: one is bound (``same_file`` when it is the
    call's own file's, ``import`` when an include makes it visible); several
    are a tie the call's own file settles, else unresolved, as is a name
    only files outside the scope declare. A name no file declares (a
    variable from the environment or the command line) makes no edge.
    """
    edges: list[Edge] = []
    for name, line, node in _make_call_sites(info):
        if name in MAKE_BUILTIN_FUNCTIONS or not functions.holders(name):
            continue
        found = functions.lookup(
            name, allow_suffix=False, caller_path=info.rel_path,
            admit=lambda s: s.path in visible,
        )
        for caller in _make_callers(node, info):
            src = caller.id if caller is not None else make_file_id("makefile", info.rel_path)
            if found.symbol is None:
                edges.append(make_unresolved_edge("makefile", src, name, line, PASS_ID, run_id))
                continue
            mark = found.resolved_by
            if found.match_type == MATCH_EXACT:
                mark = (resolved_by.SAME_FILE if found.symbol.path == info.rel_path
                        else resolved_by.IMPORT)
            edges.append(Edge.create(
                src=src,
                dst=found.symbol.id,
                edge_type="calls",
                evidence_type="ast_call",
                line=line,
                resolution_score=found.confidence,
                is_resolved=True,
                origin=PASS_ID,
                origin_run_id=run_id,
                resolved_by=mark,
            ))
    return edges


class MakeAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based Makefile analyzer.

    Uses tree-sitter-make to parse Makefiles (Makefile, makefile, *.mk, GNUmakefile).
    Extracts variables, targets, pattern rules, special targets, prerequisites,
    define blocks, and include directives.

    Overrides ``analyze`` because prerequisites and ``$(call ...)`` are
    resolved in a second pass, once every file's targets and variables are
    known (module docstring).
    """

    # WI-juzig / INV-nidul: the LANGUAGE is the taxonomy's name (``makefile``:
    # what profile detection, LanguageSpec and every file-anchored
    # Symbol.language say). ``make`` is the PASS id, pinned separately so the
    # base class does not derive it from ``lang``.
    lang = "makefile"
    pass_id = PASS_ID
    #: ``analyze`` shares both passes' files among forked workers.
    own_loop_in_workers = True
    file_patterns: ClassVar[list[str]] = ["Makefile", "makefile", "*.mk", "GNUmakefile"]
    grammar_module = "tree_sitter_make"

    def analyze(
        self,
        repo_root: Path,
        max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Run Makefile analysis: symbols per file, then prerequisites and calls."""
        import time as _time
        import warnings as _warnings

        start_time = _time.time()
        run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

        if not self._check_grammar_available():
            _warnings.warn(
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

        parser = self._create_parser()

        files_analyzed = 0
        files_skipped = 0
        warnings_list: list[str] = []

        symbols: list[Symbol] = []
        edges: list[Edge] = []
        parsed: dict[str, _MakeFile] = {}

        make_files = list(find_make_files(repo_root))

        def read_of(make_path: Path) -> _MakeRead:
            """Pass 1 of one file (``_MakeRead``)."""
            read = _MakeRead()
            try:
                rel_path = str(make_path.relative_to(repo_root))
                source = make_path.read_bytes()
                tree = parser.parse(source)
                read.counted = True

                # Process this file
                info = _MakeFile(rel_path, source, tree.root_node)
                _process_make_tree(
                    tree.root_node,
                    source,
                    rel_path,
                    info.symbols,
                    read.edges,
                    info,

                    run_id=run.execution_id,
                    abs_path=make_path,
                )
                read.info = info

            except MemoryError:
                raise  # the machine's, not the file's: the run stops (cli: exit 75)
            except Exception as e:  # pragma: no cover
                read.error = (type(e).__name__, str(e))  # pragma: no cover
            return read

        # Pass 1 of a file reads only the file, so forked workers may share
        # the files out (``files_in_workers``); what each gives is added here
        # in file order. With a file budget, the files are read here, one by
        # one, until it is spent.
        read_outcomes = files_in_workers(make_files, read_of, run) if max_files is None else None
        for index, make_path in enumerate(make_files):
            if max_files is not None and files_analyzed >= max_files:
                break  # pragma: no cover

            read = file_outcome(read_outcomes, index, make_path, read_of, run)
            if read.counted:
                files_analyzed += 1
            edges.extend(read.edges)
            if read.info is not None:
                symbols.extend(read.info.symbols)
                parsed[read.info.rel_path] = read.info
            else:  # pragma: no cover
                kind, message = read.error or ("", "")  # pragma: no cover
                files_skipped += 1  # pragma: no cover
                warnings_list.append(f"Failed to parse {make_path}: {message}")  # pragma: no cover
                run.record_failed_file(str(make_path.relative_to(repo_root)), f"{kind}: {message}")  # pragma: no cover

        # Pass 2 (WI-dijof, collect-then-resolve): every target, define and
        # variable of the run is known before a prerequisite or a call is
        # read. Names are exact case (variables: GNU make manual, "Names of
        # Variables"; targets: this analyzer's choice, the manual says
        # nothing of target-name case); each name keeps every holder
        # (ADR-0064).
        targets: dict[str, Symbol] = HolderRegistry()
        functions: dict[str, Symbol] = HolderRegistry()
        for sym in symbols:
            if sym.kind == "target":
                targets[sym.name] = sym
            elif sym.kind in ("function", "variable"):
                functions[sym.name] = sym
        visible = _make_scopes(parsed)
        target_resolver = NameResolver(targets)
        function_resolver = NameResolver(functions)

        def edges_of(info: _MakeFile) -> list[Edge]:
            """Pass 2 of one file: its prerequisite and call edges."""
            _make_root(info, parser)
            return [
                *_make_dependency_edges(
                    info, visible[info.rel_path], target_resolver, run.execution_id,
                ),
                *_make_call_edges(
                    info, visible[info.rel_path], function_resolver, run.execution_id,
                ),
            ]

        # Pass 2 of a file reads the run's tables (made before the workers
        # fork) and returns its edges, so forked workers may share the files
        # out; the edges are added in file order.
        pass2_files = list(parsed.values())
        edge_outcomes = files_in_workers(pass2_files, edges_of, run) if max_files is None else None
        for index, info in enumerate(pass2_files):
            edges.extend(file_outcome(edge_outcomes, index, info, edges_of, run))

        run.files_analyzed = files_analyzed
        run.files_skipped = files_skipped
        run.duration_ms = int((_time.time() - start_time) * 1000)
        run.warnings = warnings_list

        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            run=run,
        )


_analyzer = MakeAnalyzer()


# WI-juzig: now that ``make`` is profile-gated under the taxonomy name
# ``makefile``, its candidate set must be the profile's count (INV-hokig):
# the taxonomy globs ``Makefile``/``*.mk`` only, this pass also reads
# ``makefile`` and ``GNUmakefile``.
@register_analyzer(
    "make", languages=["makefile"], backend="tree-sitter", find_files=find_make_files,
)
def analyze_make_files(repo_root: Path) -> AnalysisResult:
    """Analyze Makefile files in the repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult with symbols and edges
    """
    return _analyzer.analyze(repo_root)
