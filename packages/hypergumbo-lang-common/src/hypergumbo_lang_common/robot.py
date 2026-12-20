# SPDX-License-Identifier: AGPL-3.0-or-later
"""Robot Framework analyzer using tree-sitter.

Robot Framework is a generic test automation framework for acceptance testing
and robotic process automation (RPA). It uses a keyword-driven approach where
test cases are written in a tabular format.

How It Works
------------
Uses TreeSitterAnalyzer base class for grammar checking. Overrides
_create_parser() to build the parser directly from the standalone
tree_sitter_robot grammar, and overrides analyze() because Robot Framework
needs cross-file state: each file's keywords and resource imports.

1. Pass 1: Extract keywords, test cases, variables, and library/resource imports
   (each file's keywords by the name Robot compares, its suites, its resources)
2. Pass 2: Extract keyword invocation edges, bound on Robot's namespace rule

Symbols Extracted
-----------------
- **Keywords**: User-defined keywords (reusable test steps)
- **Test Cases**: Individual test case definitions (kind ``test``)
- **Variables**: Suite-level variable definitions (${VAR})
- **Libraries**: External library imports (Python libraries like SeleniumLibrary)
- **Resources**: Imported .robot files that share keywords

Edges Extracted
---------------
- **calls**: Keyword invocations from test cases and keywords. The source
  is the keyword or test whose definition holds the invocation, found by
  position (a test ``Example`` in two files sent one's calls to the other
  while a name table found it), else the file's node (``make_file_id``; it
  was ``robot:<path>``, no id). The target is the user keyword Robot's own
  rule finds (``_RobotExtractor._keyword_meant``, ADR-0064): the caller's
  file, then the namespace of the suite that runs it (the suite's keywords,
  then its resource files, imported directly or through others), names
  compared with case, spaces and underscores ignored and a behaviour-driven
  prefix dropped when the whole name misses; marked ``same_file`` or
  ``import``. Two keywords at one level, or suites that run a resource file
  and find different keywords: unresolved. With no user keyword of the name,
  a keyword of BuiltIn, Collections or String
  (``_RobotExtractor.BUILTIN_KEYWORDS``, such as ``Log``) emits no edge; any
  other name is an unresolved stub (``make_unresolved_edge``; it was
  ``robot:unresolved:<keyword>``, no id: every unresolved keyword folded into
  one node). A test case is not a keyword and is never a target. This
  replaced one run-wide table of every keyword and test case keyed by the
  exact text, the last one registered winning, marked ``name``. No import
  table is handed over: the shared linkers compare names exactly. The
  analyzer sets no confidence itself: ``Edge.create`` derives it from
  ``evidence_type="ast_call_direct"`` and ``is_resolved`` (0.85 resolved,
  0.5 unresolved)
- **imports**: Resource settings only, from the file's node to the resource
  file of the tree, ``.robot`` or ``.resource`` (relative to the importing
  file, then the root;
  ``${CURDIR}`` is the file's directory), else to
  ``make_module_import_dst("robot", <path as written>)``; it was
  ``robot:resource:<path>``, no id (WI-tatop). Library settings create a
  ``library`` symbol but no edge

Why This Design
---------------
- TreeSitterAnalyzer eliminates boilerplate grammar checking and parser setup
- Robot Framework's keyword-driven approach makes cross-reference tracking valuable
- Library imports connect Robot tests to Python code
- Resource imports create dependency graphs between .robot files
- Tags are captured for filtering and categorization
"""

from __future__ import annotations

import posixpath
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TYPE_CHECKING, ClassVar

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import new_execution_id
from hypergumbo_core.ir import AnalysisRun, Edge, NodeId, PASS_VERSION, Span, Symbol, _get_python_toolchain, make_pass_id
from hypergumbo_core import resolved_by
from hypergumbo_core.analyze.base import (
    skipping_failed_file,
    AnalysisResult,
    TreeSitterAnalyzer,
    file_outcome,
    files_in_workers,
    make_doc_stable_id,
    make_doc_symbol_ids,
    make_file_id,
    make_module_import_dst,
    make_symbol_id,
    make_unresolved_edge,
    populate_docstrings_from_tree,
)
from hypergumbo_core.analyze.edge_target import in_tree_file_id
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.base import node_own_text as _get_node_text
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter


PASS_ID = make_pass_id("robot")


#: The endings of Robot Framework files: suites and resource files are
#: ``.robot``; a resource file may also be ``.resource`` (User Guide, "Resource
#: files", from memory).
ROBOT_SUFFIXES = (".robot", ".resource")


def find_robot_files(repo_root: Path) -> list[Path]:
    """Find all Robot Framework files in the repository."""
    files: list[Path] = []
    for pattern in ["**/*.robot", "**/*.resource"]:
        files.extend(find_files(repo_root, [pattern]))
    return sorted(set(files))


def normalized_keyword_name(name: str) -> str:
    """A keyword name as Robot compares it: case, spaces and underscores
    ignored (``Push Image`` = ``push_image`` = ``PushImage``)."""
    return name.lower().replace(" ", "").replace("_", "")


#: The prefixes Robot drops from a keyword name that matches nothing whole
#: (behaviour-driven style: ``Given a user``).
_BDD_PREFIXES = ("given ", "when ", "then ", "and ", "but ")



#: ``_RobotExtractor._keyword_meant``'s three answers.
_ONE, _UNDECIDED, _NONE = "one", "undecided", "none"


class _RobotExtractor:
    """Extraction logic for Robot Framework files.

    Maintains cross-file state: keywords, suites and resources per file,
    and current container tracking for edge source attribution.
    """

    # Keywords of the BuiltIn, Collections and String libraries: a call of
    # one of these names that no user keyword of the namespace takes is the
    # library's and creates no edge (compared as Robot compares names).
    BUILTIN_KEYWORDS = frozenset({
        # BuiltIn library
        "Call Method", "Catenate", "Comment", "Continue For Loop",
        "Continue For Loop If", "Convert To Binary", "Convert To Boolean",
        "Convert To Bytes", "Convert To Hex", "Convert To Integer",
        "Convert To Number", "Convert To Octal", "Convert To String",
        "Create Dictionary", "Create List", "Evaluate", "Exit For Loop",
        "Exit For Loop If", "Fail", "Fatal Error", "Get Count",
        "Get Length", "Get Library Instance", "Get Time", "Get Variable Value",
        "Get Variables", "Import Library", "Import Resource", "Import Variables",
        "Keyword Should Exist", "Length Should Be", "Log", "Log Many",
        "Log To Console", "Log Variables", "No Operation", "Pass Execution",
        "Pass Execution If", "Regexp Escape", "Reload Library", "Remove Tags",
        "Repeat Keyword", "Replace Variables", "Return From Keyword",
        "Return From Keyword If", "Run Keyword", "Run Keyword And Continue On Failure",
        "Run Keyword And Expect Error", "Run Keyword And Ignore Error",
        "Run Keyword And Return", "Run Keyword And Return If",
        "Run Keyword And Return Status", "Run Keyword And Warn On Failure",
        "Run Keyword If", "Run Keyword If All Critical Tests Passed",
        "Run Keyword If All Tests Passed", "Run Keyword If Any Critical Tests Failed",
        "Run Keyword If Any Tests Failed", "Run Keyword If Test Failed",
        "Run Keyword If Test Passed", "Run Keyword If Timeout Occurred",
        "Run Keyword Unless", "Run Keywords", "Set Global Variable",
        "Set Library Search Order", "Set Local Variable", "Set Log Level",
        "Set Suite Documentation", "Set Suite Metadata", "Set Suite Variable",
        "Set Tags", "Set Task Variable", "Set Test Documentation",
        "Set Test Message", "Set Test Variable", "Set Variable",
        "Set Variable If", "Should Be Empty", "Should Be Equal",
        "Should Be Equal As Integers", "Should Be Equal As Numbers",
        "Should Be Equal As Strings", "Should Be True", "Should Contain",
        "Should Contain Any", "Should Contain X Times", "Should End With",
        "Should Match", "Should Match Regexp", "Should Not Be Empty",
        "Should Not Be Equal", "Should Not Be Equal As Integers",
        "Should Not Be Equal As Numbers", "Should Not Be Equal As Strings",
        "Should Not Be True", "Should Not Contain", "Should Not Contain Any",
        "Should Not End With", "Should Not Match", "Should Not Match Regexp",
        "Should Not Start With", "Should Start With", "Skip", "Skip If",
        "Sleep", "Variable Should Exist", "Variable Should Not Exist",
        "Wait Until Keyword Succeeds",
        # Collections library
        "Append To List", "Combine Lists", "Convert To Dictionary",
        "Copy Dictionary", "Copy List", "Count Values In List",
        "Dictionaries Should Be Equal", "Dictionary Should Contain Item",
        "Dictionary Should Contain Key", "Dictionary Should Contain Sub Dictionary",
        "Dictionary Should Contain Value", "Dictionary Should Not Contain Key",
        "Dictionary Should Not Contain Value", "Get Dictionary Items",
        "Get Dictionary Keys", "Get Dictionary Values", "Get From Dictionary",
        "Get From List", "Get Index From List", "Get Match Count",
        "Get Matches", "Get Slice From List", "Insert Into List",
        "Keep In Dictionary", "List Should Contain Sub List",
        "List Should Contain Value", "List Should Not Contain Duplicates",
        "List Should Not Contain Value", "Lists Should Be Equal",
        "Log Dictionary", "Log List", "Pop From Dictionary",
        "Remove Duplicates", "Remove From Dictionary", "Remove From List",
        "Remove Values From List", "Reverse List", "Set List Value",
        "Set To Dictionary", "Should Contain Match", "Should Not Contain Match",
        "Sort List",
        # String library
        "Convert To Lower Case", "Convert To Title Case", "Convert To Upper Case",
        "Decode Bytes To String", "Encode String To Bytes", "Fetch From Left",
        "Fetch From Right", "Format String", "Generate Random String",
        "Get Line", "Get Line Count", "Get Lines Containing String",
        "Get Lines Matching Pattern", "Get Lines Matching Regexp",
        "Get Regexp Matches", "Get Substring", "Remove String",
        "Remove String Using Regexp", "Replace String", "Replace String Using Regexp",
        "Should Be Byte String", "Should Be Lower Case", "Should Be String",
        "Should Be Title Case", "Should Be Unicode String", "Should Be Upper Case",
        "Should Not Be String", "Split String", "Split String From Right",
        "Split String To Characters", "Split To Lines", "Strip String",
    })

    #: ``BUILTIN_KEYWORDS`` as Robot compares names.
    _BUILTIN_KEYS = frozenset(normalized_keyword_name(k) for k in BUILTIN_KEYWORDS)

    def __init__(self, repo_root: Path, execution_id: str) -> None:
        self.repo_root = repo_root
        self._symbols: list[Symbol] = []
        self._edges: list[Edge] = []
        # Per file: its keywords by the name Robot compares
        # (``normalized_keyword_name``), in definition order; the files that
        # hold test cases (suites); the tree files its ``Resource`` settings
        # name, in order. Read by ``_keyword_meant``.
        self._keywords: dict[str, dict[str, list[Symbol]]] = {}
        self._suites: set[str] = set()
        self._resources: dict[str, list[str]] = {}
        #: A tree file's node id -> its path (``_resource_dst`` answers ids).
        self._file_of_id: dict[str, str] = {}
        self._closures: dict[str, list[str]] = {}
        self._executing: dict[str, list[str]] = {}
        self._current_container: NodeId | None = None
        # The keyword or test each definition declares, by (file, first line):
        # a call is drawn from the definition that holds it. The name table
        # below is global, so a test ``Example`` in two files sent every
        # call of one to the other's symbol (WI-tatop).
        self._declared_at: dict[tuple[str, int], NodeId] = {}
        self._execution_id = execution_id
        self._files_analyzed = 0

    def extract_symbols(self, node: "tree_sitter.Node", path: Path) -> None:
        """Extract symbols from a syntax tree node."""
        if node.type == "keyword_definition":
            self._extract_keyword(node, path)
        elif node.type == "test_case_definition":
            self._extract_test_case(node, path)
        elif node.type == "variable_definition":
            self._extract_variable(node, path)
        elif node.type == "setting_statement":
            self._extract_setting(node, path)

        for child in node.children:
            self.extract_symbols(child, path)

    def _extract_keyword(self, node: "tree_sitter.Node", path: Path) -> None:
        """Extract a keyword definition."""
        name = None
        arguments: list[str] = []
        documentation = ""
        tags: list[str] = []

        for child in node.children:
            if child.type == "name":
                name = _get_node_text(child).strip()
            elif child.type == "body":
                for body_child in child.children:
                    if body_child.type == "keyword_setting":
                        setting_name = None
                        for sc in body_child.children:
                            if sc.type == "keyword_setting_name":
                                setting_name = _get_node_text(sc)
                            elif sc.type == "arguments" and setting_name:
                                if setting_name == "Arguments":
                                    for arg in sc.children:
                                        if arg.type == "argument":
                                            arg_text = _get_node_text(arg).strip()
                                            # Extract variable name from ${var}
                                            if arg_text.startswith("${") and arg_text.endswith("}"):
                                                arg_text = arg_text[2:-1]
                                            arguments.append(arg_text)
                                elif setting_name == "Documentation":
                                    documentation = " ".join(
                                        _get_node_text(arg).strip()
                                        for arg in sc.children
                                        if arg.type == "argument"
                                    )
                                elif setting_name == "Tags":
                                    tags = [
                                        _get_node_text(arg).strip()
                                        for arg in sc.children
                                        if arg.type == "argument"
                                    ]

        if not name:
            return  # pragma: no cover

        rel_path = path.relative_to(self.repo_root)

        # Build signature
        if arguments:
            signature = f"{name}({', '.join(arguments)})"
        else:
            signature = f"{name}()"

        span = Span(
            start_line=node.start_point[0] + 1,
            start_col=node.start_point[1],
            end_line=node.end_point[0] + 1,
            end_col=node.end_point[1],
        )

        # node.id and canonical stable_id are minted together from one arg set
        # (make_doc_symbol_ids) so they can never drift (INV-dulah). node.id
        # carries the start_line, disambiguating same-name siblings.
        symbol_id, stable_id = make_doc_symbol_ids(
            "robot", rel_path, "keyword", name,
            span.start_line, span.end_line,
        )

        meta: dict[str, Any] = {"arguments": arguments}
        if documentation:
            meta["documentation"] = documentation
        if tags:
            meta["tags"] = tags

        symbol = Symbol(
            id=symbol_id,
            stable_id=stable_id,
            name=name,
            kind="keyword",
            language="robot",
            path=str(rel_path),
            span=span,
            origin=PASS_ID,
            signature=signature,
            meta=meta,
        )
        self._symbols.append(symbol)
        self._keywords.setdefault(rel_path.as_posix(), {}).setdefault(
            normalized_keyword_name(name), [],
        ).append(symbol)
        self._declared_at[(rel_path.as_posix(), span.start_line)] = symbol_id

    def _extract_test_case(self, node: "tree_sitter.Node", path: Path) -> None:
        """Extract a test case definition."""
        name = None
        documentation = ""
        tags: list[str] = []

        for child in node.children:
            if child.type == "name":
                name = _get_node_text(child).strip()
            elif child.type == "body":
                for body_child in child.children:
                    if body_child.type == "test_case_setting":
                        setting_name = None
                        for sc in body_child.children:
                            if sc.type == "test_case_setting_name":
                                setting_name = _get_node_text(sc)
                            elif sc.type == "arguments" and setting_name:
                                if setting_name == "Documentation":
                                    documentation = " ".join(
                                        _get_node_text(arg).strip()
                                        for arg in sc.children
                                        if arg.type == "argument"
                                    )
                                elif setting_name == "Tags":
                                    tags = [
                                        _get_node_text(arg).strip()
                                        for arg in sc.children
                                        if arg.type == "argument"
                                    ]

        if not name:
            return  # pragma: no cover

        rel_path = path.relative_to(self.repo_root)

        span = Span(
            start_line=node.start_point[0] + 1,
            start_col=node.start_point[1],
            end_line=node.end_point[0] + 1,
            end_col=node.end_point[1],
        )

        # node.id and canonical stable_id are minted together from one arg set
        # (make_doc_symbol_ids) so they can never drift (INV-dulah). node.id
        # carries the start_line, disambiguating same-name siblings. The kind
        # word is the Symbol's own kind, ``test`` (ADR-0036 Ruling 2); it also
        # feeds the stable id, which hashed the role word ``test_case`` before
        # the v15 stable-id scheme.
        symbol_id, stable_id = make_doc_symbol_ids(
            "robot", rel_path, "test", name,
            span.start_line, span.end_line,
        )

        meta: dict[str, Any] = {"test_dialect": "robot"}
        if documentation:
            meta["documentation"] = documentation
        if tags:
            meta["tags"] = tags

        symbol = Symbol(
            id=symbol_id,
            stable_id=stable_id,
            name=name,
            kind="test",
            language="robot",
            path=str(rel_path),
            span=span,
            origin=PASS_ID,
            signature=name,
            meta=meta,
        )
        self._symbols.append(symbol)
        # A test case is not a keyword: nothing calls it by name. Its file is
        # a suite, whose namespace its own and its resources' keywords form.
        self._suites.add(rel_path.as_posix())
        self._declared_at[(rel_path.as_posix(), span.start_line)] = symbol_id

    def _extract_variable(self, node: "tree_sitter.Node", path: Path) -> None:
        """Extract a suite-level variable definition."""
        var_name = None
        value = ""

        for child in node.children:
            if child.type == "variable_name":
                var_name = _get_node_text(child).strip()
            elif child.type == "arguments":
                # Get the first argument as the value
                for arg in child.children:
                    if arg.type == "argument":
                        value = _get_node_text(arg).strip()
                        break

        if not var_name:
            return  # pragma: no cover

        rel_path = path.relative_to(self.repo_root)

        span = Span(
            start_line=node.start_point[0] + 1,
            start_col=node.start_point[1],
            end_line=node.end_point[0] + 1,
            end_col=node.end_point[1],
        )

        # ADR-0036 Ruling 1: the id's name slot is the Symbol's name,
        # ``${NAME}`` (it held the bare ``NAME``). The stable id still hashes
        # the bare name: make_doc_stable_id with the arguments
        # make_doc_symbol_ids passed it, so the two cannot drift and no
        # identity moves. node.id carries the start_line, disambiguating
        # same-name siblings.
        name = f"${{{var_name}}}"  # Include ${} for clarity
        symbol_id = make_symbol_id(
            "robot", str(rel_path), span.start_line, span.end_line, name, "variable",
        )
        stable_id = make_doc_stable_id(
            "robot", str(rel_path), "variable", var_name, span.start_line, span.end_line,
        )

        symbol = Symbol(
            id=symbol_id,
            stable_id=stable_id,
            name=name,
            kind="variable",
            language="robot",
            path=str(rel_path),
            span=span,
            origin=PASS_ID,
            signature=f"${{{var_name}}} = {value}" if value else f"${{{var_name}}}",
            meta={"value": value} if value else {},
        )
        self._symbols.append(symbol)

    def _extract_setting(self, node: "tree_sitter.Node", path: Path) -> None:
        """Extract Library and Resource imports."""
        setting_name = None
        setting_value = ""

        for child in node.children:
            if child.type == "setting_name":
                setting_name = _get_node_text(child).strip()
            elif child.type == "arguments":
                for arg in child.children:
                    if arg.type == "argument":
                        setting_value = _get_node_text(arg).strip()
                        break

        if not setting_name or not setting_value:
            return  # pragma: no cover - malformed settings are syntax errors

        rel_path = path.relative_to(self.repo_root)

        if setting_name == "Library":
            span = Span(
                start_line=node.start_point[0] + 1,
                start_col=node.start_point[1],
                end_line=node.end_point[0] + 1,
                end_col=node.end_point[1],
            )
            # node.id and canonical stable_id are minted together from one arg
            # set (make_doc_symbol_ids) so they can never drift (INV-dulah).
            # node.id carries the start_line, disambiguating same-name
            # siblings.
            symbol_id, stable_id = make_doc_symbol_ids(
                "robot", rel_path, "library", setting_value,
                span.start_line, span.end_line,
            )
            symbol = Symbol(
                id=symbol_id,
                stable_id=stable_id,
                name=setting_value,
                kind="library",
                language="robot",
                path=str(rel_path),
                span=span,
                origin=PASS_ID,
                signature=f"Library: {setting_value}",
                meta={"import_type": "library"},
            )
            self._symbols.append(symbol)

        elif setting_name == "Resource":
            span = Span(
                start_line=node.start_point[0] + 1,
                start_col=node.start_point[1],
                end_line=node.end_point[0] + 1,
                end_col=node.end_point[1],
            )
            # node.id and canonical stable_id are minted together from one arg
            # set (make_doc_symbol_ids) so they can never drift (INV-dulah).
            # node.id carries the start_line, disambiguating same-name
            # siblings.
            symbol_id, stable_id = make_doc_symbol_ids(
                "robot", rel_path, "resource", setting_value,
                span.start_line, span.end_line,
            )
            symbol = Symbol(
                id=symbol_id,
                stable_id=stable_id,
                name=setting_value,
                kind="resource",
                language="robot",
                path=str(rel_path),
                span=span,
                origin=PASS_ID,
                signature=f"Resource: {setting_value}",
                meta={"import_type": "resource"},
            )
            self._symbols.append(symbol)

            # The resource file of the tree it names, else a stand-in for
            # the path as written (WI-tatop: ``robot:<path>`` ->
            # ``robot:resource:<file>`` was no id at either end).
            dst, in_tree = self._resource_dst(path, setting_value)
            imported = self._file_of_id.get(dst) if in_tree else None
            if imported is not None:
                self._resources.setdefault(rel_path.as_posix(), []).append(imported)
            edge = Edge.create(
                src=make_file_id("robot", rel_path.as_posix()),
                dst=dst,
                is_resolved=in_tree,
                edge_type="imports",
                line=node.start_point[0] + 1,
                origin=PASS_ID,
                origin_run_id=self._execution_id,
                evidence_type="static",
                evidence_lang="robot",
            )
            self._edges.append(edge)

    def _resource_dst(self, path: Path, written: str) -> tuple[str, bool]:
        """The dst of ``Resource  <written>`` and whether it is a file of the tree.

        Robot looks a resource up relative to the importing file's directory,
        then on its module search path (taken here as the repository root).
        ``${CURDIR}`` is the importing file's directory.
        """
        rel = path.relative_to(self.repo_root).as_posix()
        here = posixpath.dirname(rel)
        name = written.replace("${CURDIR}/", "./")
        found = in_tree_file_id(
            path, rel, [posixpath.join(here, name), name],
            own_lang="robot", own_suffixes=ROBOT_SUFFIXES,
        )
        if found is not None:
            return found, True
        return make_module_import_dst("robot", written), False

    def extract_edges(self, node: "tree_sitter.Node", path: Path) -> None:
        """Extract call edges from the syntax tree."""
        # Track current container for source attribution
        if node.type in ("keyword_definition", "test_case_definition"):
            rel = path.relative_to(self.repo_root).as_posix()
            self._current_container = self._declared_at.get(
                (rel, node.start_point[0] + 1),
            )
            self._extract_edges_from_children(node, path)
            self._current_container = None
            return

        elif node.type == "keyword_invocation":
            self._extract_keyword_call(node, path)

        for child in node.children:
            self.extract_edges(child, path)

    def _extract_edges_from_children(self, node: "tree_sitter.Node", path: Path) -> None:
        """Extract edges from children nodes."""
        for child in node.children:
            self.extract_edges(child, path)

    def _extract_keyword_call(self, node: "tree_sitter.Node", path: Path) -> None:
        """Extract a keyword call edge."""
        keyword_name = None
        rel_path = path.relative_to(self.repo_root)

        for child in node.children:
            if child.type == "keyword":
                keyword_name = _get_node_text(child).strip()
                break

        if not keyword_name:
            return  # pragma: no cover

        # The definition holding the call, else the file's node.
        src = self._current_container or make_file_id("robot", rel_path.as_posix())
        line = node.start_point[0] + 1

        found, target, scoped_by = self._keyword_meant(rel_path.as_posix(), keyword_name)
        if target is None:
            # A user keyword wins over a library's of the same name; with
            # none, a keyword of BuiltIn, Collections or String is the
            # library's, and makes no edge (as before, now as Robot compares).
            if found == _NONE and any(
                key in self._BUILTIN_KEYS for key in self._keys_tried(keyword_name)
            ):
                return
            # A library's keyword, or one no namespace of the tree settles.
            self._edges.append(make_unresolved_edge(
                "robot", src, keyword_name, line, PASS_ID, self._execution_id,
            ))
            return

        # A keyword invocation is a direct call (ast_call_direct); Edge.create
        # derives the confidence (ADR-0039, ADR-0037).
        self._edges.append(Edge.create(
            src=src,
            dst=target.id,
            edge_type="calls",
            line=line,
            origin=PASS_ID,
            origin_run_id=self._execution_id,
            evidence_type="ast_call_direct",
            is_resolved=True,
            evidence_lang="robot",
            resolved_by=scoped_by,
        ))

    @staticmethod
    def _keys_tried(name: str) -> list[str]:
        """The names a call is looked up by, in Robot's order: the name
        whole, then without a behaviour-driven prefix."""
        keys = [normalized_keyword_name(name)]
        lowered = name.lower()
        for prefix in _BDD_PREFIXES:
            if lowered.startswith(prefix):
                keys.append(normalized_keyword_name(name[len(prefix):]))
                break
        return keys

    def _closure(self, rel: str) -> list[str]:
        """The resource files ``rel`` imports, directly or through the ones
        it imports (Robot's imports are recursive), first import first."""
        if rel not in self._closures:
            seen: list[str] = []
            stack = list(reversed(self._resources.get(rel, [])))
            while stack:
                resource = stack.pop()
                if resource in seen or resource == rel:
                    continue
                seen.append(resource)
                stack.extend(reversed(self._resources.get(resource, [])))
            self._closures[rel] = seen
        return self._closures[rel]

    def index_executing_suites(self) -> None:
        """Record, for every resource file, the suites whose namespace holds
        it. Called once, after every file's symbols and imports are read and
        before any call is bound: a plain step of the run, not a fill on
        first use."""
        executing: dict[str, list[str]] = {}
        for suite in sorted(self._suites):
            for resource in self._closure(suite):
                executing.setdefault(resource, []).append(suite)
        self._executing = executing

    def _executing_suites(self, rel: str) -> list[str]:
        """The suites of the tree whose namespace holds the resource file
        ``rel``: the ones that run its keywords."""
        return self._executing.get(rel, [])

    def _in_namespace(self, root: str, key: str) -> tuple[Symbol, ...]:
        """The keywords named ``key`` in the namespace of the file ``root``:
        its own, else those of its resource closure (all one level)."""
        own = self._keywords.get(root, {}).get(key, [])
        if own:
            return tuple(own)
        return tuple(
            keyword for resource in self._closure(root)
            for keyword in self._keywords.get(resource, {}).get(key, [])
        )

    def _keyword_meant(
        self, rel: str, name: str,
    ) -> tuple[str, Symbol | None, str | None]:
        """The user keyword a call of ``name`` in the file ``rel`` runs, on
        Robot's rule ("Keyword namespaces" in the User Guide, from memory;
        not re-read here): a keyword of the caller's own file first; then the
        namespace of the suite that runs it: the suite file's own keywords,
        then the keywords of every resource file the suite imports, directly
        or not. Two at one level is an error in Robot, and unresolved here.

        A call in a SUITE is looked up in its own namespace. A call in a
        RESOURCE file runs in the namespace of each suite that imports it:
        bound only when every such suite whose namespace holds a keyword of
        the name gives the same one (a suite that holds none runs a library's
        keyword of the name, or fails: harbor's ``API_DB.robot`` imports
        ``Docker-Util.robot`` without the ``Util.robot`` whose keywords it
        calls, which every other suite imports); a resource file no suite of
        the tree imports is looked up in its own closure.

        Returns ``(found, target, resolved_by)``: ``found`` is ``_ONE``,
        ``_UNDECIDED`` (several keywords, or suites that disagree) or
        ``_NONE``; ``target`` and ``resolved_by`` only for ``_ONE``
        (``same_file`` for the caller's own file, ``import`` for a keyword
        reached through ``Resource`` settings)."""
        for key in self._keys_tried(name):
            own = self._keywords.get(rel, {}).get(key, [])
            if len(own) == 1:
                return _ONE, own[0], resolved_by.SAME_FILE
            if own:
                return _UNDECIDED, None, None
            roots = [rel] if rel in self._suites else (self._executing_suites(rel) or [rel])
            # Each suite's answer, keyed by the ids it holds (a Symbol is no
            # set member); a suite that holds no keyword of the name is left out.
            answers = {
                tuple(k.id for k in found): found
                for found in (self._in_namespace(root, key) for root in roots) if found
            }
            if not answers:
                continue
            only = next(iter(answers.values())) if len(answers) == 1 else ()
            if len(only) == 1:
                return _ONE, only[0], resolved_by.IMPORT
            return _UNDECIDED, None, None
        return _NONE, None, None


@dataclass
class _RobotRead:
    """What Pass 1 gives for one file: its symbols and imports edges, its
    entries in the run's tables (``_RobotExtractor``), and whether it was
    read whole (counted as analyzed)."""

    symbols: list[Symbol]
    edges: list[Edge]
    keywords: dict[str, dict[str, list[Symbol]]]
    suites: set[str]
    resources: dict[str, list[str]]
    declared_at: dict[tuple[str, int], NodeId]
    analyzed: bool


class RobotAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based analyzer for Robot Framework files.

    Extracts keywords, test cases, variables, library/resource imports,
    and keyword invocation edges. Uses grammar_module for tree-sitter-robot.
    """

    lang = "robot"
    file_patterns: ClassVar[list[str]] = ["**/*.robot", "**/*.resource"]
    grammar_module = "tree_sitter_robot"
    # Both passes of analyze() run per file in forked workers (files_in_workers).
    own_loop_in_workers: ClassVar[bool] = True

    def _create_parser(self) -> "tree_sitter.Parser":
        """Create Robot Framework parser from standalone grammar."""
        import tree_sitter
        from tree_sitter_robot import language

        return tree_sitter.Parser(tree_sitter.Language(language()))

    def analyze(self, repo_root: Path, max_files: int | None = None) -> AnalysisResult:
        """Run Robot Framework analysis with each file's keywords and resources."""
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

        start_time = time.time()

        files = find_robot_files(repo_root)
        if not files:
            return AnalysisResult(
                symbols=[],
                edges=[],
                run=None,
            )

        parser = self._create_parser()
        execution_id = new_execution_id()
        extractor = _RobotExtractor(repo_root, execution_id)
        for path in files:
            rel = path.relative_to(repo_root).as_posix()
            extractor._file_of_id[make_file_id("robot", rel)] = rel

        # The run exists before the files are read, so a file whose reading
        # raises is recorded on it (``skipping_failed_file``).
        run = AnalysisRun(
            pass_id=PASS_ID,
            execution_id=execution_id,
            version=PASS_VERSION,
            toolchain=_get_python_toolchain(),
        )
        # Pass 1: Extract symbols. A file's symbols, imports edges and its
        # entries in the run's tables (its keywords, whether it is a suite,
        # its resources, its definitions by line) read only the file and the
        # tree's file ids, so forked workers may share the files out
        # (``files_in_workers``): a file starts from empty tables and returns
        # them (what it made before an error included), and they are added
        # here in file order.
        def symbols_of(path: Path) -> _RobotRead:
            extractor._symbols, extractor._edges = [], []
            extractor._keywords, extractor._suites = {}, set()
            extractor._resources, extractor._declared_at = {}, {}
            analyzed = False
            with skipping_failed_file(run, str(path.relative_to(repo_root)), "symbols"):
                content = path.read_bytes()
                tree = parser.parse(content)
                extractor.extract_symbols(tree.root_node, path)
                populate_docstrings_from_tree(tree.root_node, content, extractor._symbols)
                analyzed = True
            return _RobotRead(
                extractor._symbols, extractor._edges, extractor._keywords,
                extractor._suites, extractor._resources, extractor._declared_at, analyzed,
            )

        symbols: list[Symbol] = []
        edges: list[Edge] = []
        keywords: dict[str, dict[str, list[Symbol]]] = {}
        suites: set[str] = set()
        resources: dict[str, list[str]] = {}
        declared_at: dict[tuple[str, int], NodeId] = {}
        symbol_outcomes = files_in_workers(files, symbols_of, run)
        for index, path in enumerate(files):
            read = file_outcome(symbol_outcomes, index, path, symbols_of, run)
            symbols.extend(read.symbols)
            edges.extend(read.edges)
            keywords.update(read.keywords)
            suites.update(read.suites)
            resources.update(read.resources)
            declared_at.update(read.declared_at)
            extractor._files_analyzed += int(read.analyzed)
        extractor._symbols, extractor._edges = symbols, edges
        extractor._keywords, extractor._suites = keywords, suites
        extractor._resources, extractor._declared_at = resources, declared_at

        extractor.index_executing_suites()

        # Pass 2: Extract edges. Each file's calls read the file and the
        # tables Pass 1 built and change nothing else, so forked workers may
        # share the files out: a file starts from no edges and no enclosing
        # definition and returns its edges (those made before an error
        # included), added here in file order.
        def edges_of(path: Path) -> list[Edge]:
            extractor._edges, extractor._current_container = [], None
            with skipping_failed_file(run, str(path.relative_to(repo_root)), "edges"):
                content = path.read_bytes()
                tree = parser.parse(content)
                extractor.extract_edges(tree.root_node, path)
            return extractor._edges

        edge_outcomes = files_in_workers(files, edges_of, run)
        for index, path in enumerate(files):
            edges.extend(file_outcome(edge_outcomes, index, path, edges_of, run))
        extractor._edges = edges

        duration_ms = int((time.time() - start_time) * 1000)

        run.duration_ms = duration_ms
        run.files_analyzed = extractor._files_analyzed

        return AnalysisResult(
            symbols=extractor._symbols,
            edges=extractor._edges,
            run=run,
        )


_analyzer = RobotAnalyzer()


def is_robot_tree_sitter_available() -> bool:
    """Check if tree-sitter-robot is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("robot", language_state="no_taxonomy_spec")  # WI-futin
def analyze_robot(repo_root: Path) -> AnalysisResult:
    """Analyze Robot Framework files in a repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult containing extracted symbols and edges
    """
    return _analyzer.analyze(repo_root)
