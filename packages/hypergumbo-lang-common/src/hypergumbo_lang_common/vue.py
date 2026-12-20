# SPDX-License-Identifier: AGPL-3.0-or-later
"""Vue.js component analyzer using tree-sitter.

Vue.js is a progressive JavaScript framework for building user interfaces.
.vue files (Single-File Components) contain template, script, and style
sections in a single file.

How It Works
------------
Uses TreeSitterAnalyzer base class for grammar checking and parser creation.
1. Uses tree-sitter-vue grammar from tree-sitter-language-pack
2. Extracts component structure (template, script, style)
3. Identifies component references and directive usage
4. Parses the script section (regex) for ``.vue`` component imports and
   Options-API ``props``

Symbols Extracted
-----------------
- **Directives**: Vue directives (v-if, v-for, v-model, @click, :prop),
  named by element and directive (``button:v-on:click``); the directive
  alone is the signature, the element ``meta['element']``
- **Slots**: Named and default slot definitions
- **Props**: Options-API ``props`` definitions (array or object syntax)
- **Style blocks**: one ``style_block`` per ``<style>``, recording
  ``scoped`` / ``module`` / ``lang``

Note: Methods and computed properties are NOT extracted here. The JS/TS
tree-sitter analyzer handles ``<script>`` sections with full tree-sitter
precision, emitting these as ``language="javascript"`` (or ``"typescript"``
for ``lang="ts"``) symbols. Duplicating
them here with regex would create orphaned ``language="vue"`` symbols.

Edges Extracted
---------------
- **imports**: from the .vue file to each component its template uses
  (capitalized tags, or hyphenated tags that are not HTML or Vue
  built-ins). When the script imports it by a relative path
  (``./Kid.vue``) and that file is in the tree, the edge ends on the
  file's node (``file_reference_dst``); an aliased (``@/...``) or missing
  path keeps ``vue:<path>:0-0:<Name>:component`` for the Vue component
  linker; a tag with no import is an unresolved dangling component target
  (the edge type is canonical `imports`, ADR-0023 §6)

Identity
--------
Every symbol mints ``make_doc_symbol_ids`` from its own name, so the
id's name slot is the sanitized name (ADR-0036 Ruling 1). A directive and a
slot hash the chain of elements around their element (``template/div``), and a directive
also the expression it binds, in canonical spacing (``layout_free``: the
expression is code, so ``tab  ===  'a'`` is ``tab === 'a'``, a string
keeping its spaces), so ``<p v-if="loading">`` and ``<p v-if="error">``
under one ``div`` are two identities and deleting the first moves nothing
(history: WI-tusad); a ``<style>`` block hashes its attributes (``scoped``,
``module``, ``lang``), so a global and a scoped block do not tie. Two identical
directives in one element chain are a same-scope tie (ADR-0035 §1).

Why This Design
---------------
- Vue uses single-file components with three sections
- Understanding component hierarchy reveals app architecture
- Directive usage shows data binding and event patterns
- Props and slots describe the component's public interface
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Optional

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    file_outcome,
    files_in_workers,
    skipping_failed_file,
    claim_declaration_silence,
    AnalysisResult,
    TreeSitterAnalyzer,
    ancestor_labels,
    distinguish_same_line_ids,
    html_element_tag,
    layout_free,
    make_doc_symbol_ids,
    make_file_id,
    populate_docstrings_from_tree,
)
from hypergumbo_core.analyze.file_records import file_reference_dst
from hypergumbo_core.analyze.registry import MergeDisjoint, register_analyzer
from hypergumbo_core.analyze.base import node_own_text as _get_node_text
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter


PASS_ID = make_pass_id("vue")


def find_vue_files(repo_root: Path) -> list[Path]:
    """Find all Vue component files in the repository."""
    return sorted(find_files(repo_root, ["*.vue"]))



# Identifiers that are Vue runtime built-ins, not component methods.
_VUE_RUNTIME_NAMES = frozenset({
    "$emit", "$event", "$refs", "$el", "$nextTick", "$parent", "$root",
    "$data", "$options", "$slots", "$attrs", "$forceUpdate", "$destroy",
    "$watch", "$set", "$delete", "$on", "$off", "$once",
    "true", "false", "null", "undefined",
    "console", "window", "document", "Math", "Date", "Object", "Array",
    "String", "Number", "Boolean", "JSON", "parseInt", "parseFloat",
    "isNaN", "typeof", "instanceof", "new", "delete",
})

# Matches the first JS identifier in a handler expression.
_HANDLER_IDENT_RE = re.compile(r"[a-zA-Z_$][a-zA-Z0-9_$]*")


def _extract_handler_name(directive_text: str) -> str:
    """Extract the method name from a v-on directive expression.

    Given ``@click="handleDelete(item)"`` returns ``"handleDelete"``.
    Returns empty string for inline expressions, Vue built-ins, or
    when the handler name cannot be determined.
    """
    parts = directive_text.split("=", 1)
    if len(parts) < 2:
        return ""
    value = parts[1].strip().strip("\"'")
    if not value:
        return ""
    m = _HANDLER_IDENT_RE.match(value)
    if not m:
        return ""
    name = m.group(0)
    if name in _VUE_RUNTIME_NAMES:
        return ""
    return name


# Built-in HTML elements should not be treated as components
HTML_ELEMENTS = {
    "a", "abbr", "address", "area", "article", "aside", "audio", "b", "base",
    "bdi", "bdo", "blockquote", "body", "br", "button", "canvas", "caption",
    "cite", "code", "col", "colgroup", "data", "datalist", "dd", "del",
    "details", "dfn", "dialog", "div", "dl", "dt", "em", "embed", "fieldset",
    "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5",
    "h6", "head", "header", "hgroup", "hr", "html", "i", "iframe", "img",
    "input", "ins", "kbd", "label", "legend", "li", "link", "main", "map",
    "mark", "menu", "meta", "meter", "nav", "noscript", "object", "ol",
    "optgroup", "option", "output", "p", "picture", "pre", "progress", "q",
    "rp", "rt", "ruby", "s", "samp", "script", "section", "select", "slot",
    "small", "source", "span", "strong", "style", "sub", "summary", "sup",
    "table", "tbody", "td", "template", "textarea", "tfoot", "th", "thead",
    "time", "title", "tr", "track", "u", "ul", "var", "video", "wbr",
    # SVG elements
    "svg", "path", "circle", "rect", "line", "polyline", "polygon", "text",
    "g", "defs", "use", "symbol", "clipPath", "mask", "pattern", "image",
    "linearGradient", "radialGradient", "stop", "filter", "feBlend",
    "feColorMatrix", "feGaussianBlur",
}

# Vue built-in components
VUE_BUILTINS = {
    "component", "transition", "transition-group", "keep-alive", "slot",
    "teleport", "suspense", "router-view", "router-link",
}


def _extract_braced_content(text: str, start_pos: int) -> str:
    """Extract content between matching braces, handling nesting."""
    if start_pos >= len(text) or text[start_pos] != "{":
        return ""  # pragma: no cover

    depth = 0
    i = start_pos
    while i < len(text):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start_pos:i + 1]
        i += 1
    return ""  # pragma: no cover - unclosed brace


def _attribute_value(attribute: "tree_sitter.Node") -> str:
    """The value bound by a directive attribute (``first`` in ``v-if="first"``),
    or ``""`` for a bare one (``v-show``, ``v-else``)."""
    for child in attribute.children:
        if child.type == "attribute_value":
            return _get_node_text(child)
        if child.type == "quoted_attribute_value":
            return _get_node_text(child)[1:-1]
    return ""


def _split_directive_attribute(text: str, value: str) -> list[tuple[str, str]]:
    """The directives one ``directive_attribute`` node holds, each as
    ``(its text, its bound value)``.

    tree-sitter-vue does not know Vue 3.4's valueless same-name shorthand
    (``:album`` for ``:album="album"``): it reads it and the attributes after
    it as ONE node, ``:album\n    :layout="x"``, whose text read whole
    would be one directive named ``v-bind:album\n    :layout``, newline
    included (history: WI-radim). Each whitespace-separated name
    before the ``=`` is its own directive; only the last has the value. A
    directive name holds no whitespace, so a node with one name is returned
    as it is.
    """
    head = text.split("=", 1)[0]
    names = head.split()
    if len(names) <= 1:
        return [(text, value)]
    return [(name, "") for name in names[:-1]] + [(names[-1] + text[len(head):], value)]


def _enclosing_elements(tag: "tree_sitter.Node") -> list[str]:
    """The tag names of the elements around the element ``tag`` opens,
    outermost first (``template``, ``div`` ...)."""
    element = tag.parent
    return ancestor_labels(element, html_element_tag) if element is not None else []


def _build_style_signature(is_scoped: bool, is_module: bool, lang: str) -> str:
    """Build signature string for style block."""
    parts = ["<style"]
    if is_scoped:
        parts.append(" scoped")
    if is_module:
        parts.append(" module")
    if lang != "css":
        parts.append(' lang="')
        parts.append(lang)
        parts.append('"')
    parts.append(">")
    return "".join(parts)


class VueAnalyzer(TreeSitterAnalyzer):
    """Analyzer for Vue component files using TreeSitterAnalyzer base class."""

    lang = "vue"
    file_patterns: ClassVar[list[str]] = ["*.vue"]
    language_pack_name = "vue"
    #: ``analyze`` shares its files among forked workers.
    own_loop_in_workers: ClassVar[bool] = True

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """Override analyze for Vue's single-file component parsing."""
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

        files = find_vue_files(repo_root)
        if not files:
            return AnalysisResult(
                symbols=[],
                edges=[],
                run=None,
            )

        parser = self._create_parser()
        symbols: list[Symbol] = []
        edges: list[Edge] = []
        files_analyzed = 0

        def read(path: Path) -> Optional[tuple[list[Symbol], list[Edge], bool]]:
            """The file's symbols and edges and whether its reading raised
            (then both are empty); ``None`` if it could not be read."""
            try:
                content = path.read_bytes()
            except OSError:  # pragma: no cover
                return None
            # A file whose reading raises is recorded, and what it added is
            # dropped.
            file_symbols: list[Symbol] = []
            file_edges: list[Edge] = []
            with skipping_failed_file(run, str(path.relative_to(repo_root)), "symbols") as failure:
                tree = parser.parse(content)
                current_imports: dict[str, str] = {}
                self._extract_symbols(
                    tree.root_node, path, repo_root, content,
                    file_symbols, file_edges, current_imports, run.execution_id,
                )
                # Two same directives on one line (``<span v-if="a"></span>
                # <span v-if="b"></span>``) would share a node id: the second
                # gets ``@<column>``. No edge of this pass names a member's id.
                distinguish_same_line_ids(file_symbols)
                populate_docstrings_from_tree(tree.root_node, content, file_symbols)
            if failure.failed:
                return [], [], True
            return file_symbols, file_edges, False

        # A file's reading sees only the file: forked workers may share the
        # files out (``files_in_workers``); the results are added in file order.
        outcomes = files_in_workers(files, read, run)
        for index, path in enumerate(files):
            found = file_outcome(outcomes, index, path, read, run)
            if found is None:  # pragma: no cover - the file could not be read
                continue
            file_symbols, file_edges, failed = found
            if failed:
                run.files_skipped += 1
            else:
                symbols.extend(file_symbols)
                edges.extend(file_edges)
                files_analyzed += 1

        duration_ms = int((_time.time() - start_time) * 1000)
        run.files_analyzed = files_analyzed
        claim_declaration_silence(run, symbols, symbols, edges)
        run.duration_ms = duration_ms

        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            run=run,
        )

    def _extract_symbols(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        content: bytes, symbols: list[Symbol], edges: list[Edge],
        current_imports: dict[str, str],
        execution_id: str,
    ) -> None:
        """Extract symbols from a syntax tree node.

        Process in two passes: script first (to collect imports), then template.
        """
        # First pass: extract script content to populate imports
        self._extract_script_pass(node, path, repo_root, content, symbols, current_imports)

        # Second pass: extract template and style content
        self._extract_template_style_pass(node, path, repo_root, content, symbols, edges, current_imports, execution_id)

    def _extract_script_pass(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        content: bytes, symbols: list[Symbol], current_imports: dict[str, str],
    ) -> None:
        """First pass: extract script content to populate imports."""
        if node.type == "script_element":
            self._extract_script_content(node, path, repo_root, symbols, current_imports)

        for child in node.children:
            self._extract_script_pass(child, path, repo_root, content, symbols, current_imports)

    def _extract_template_style_pass(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        content: bytes, symbols: list[Symbol], edges: list[Edge],
        current_imports: dict[str, str],
        execution_id: str,
    ) -> None:
        """Second pass: extract template and style content.

        A ``template_element`` is extracted whole, and its subtree is not
        walked again here: a ``<template v-if>`` nested in it is a
        ``template_element`` too, and walking into it would emit everything
        inside it once more per enclosing ``<template>``, many nodes sharing
        one id (history: WI-supar).
        """
        if node.type == "template_element":
            self._extract_template_content(node, path, repo_root, symbols, edges, current_imports, execution_id)
            return
        if node.type == "style_element":
            self._extract_style_info(node, path, repo_root, symbols)

        for child in node.children:
            self._extract_template_style_pass(child, path, repo_root, content, symbols, edges, current_imports, execution_id)

    def _extract_script_content(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        symbols: list[Symbol], current_imports: dict[str, str],
    ) -> None:
        """Extract component definition from script element."""
        for child in node.children:
            if child.type == "raw_text":
                script_content = _get_node_text(child)
                base_line = child.start_point[0] + 1
                self._parse_script(script_content, path, repo_root, base_line, symbols, current_imports)
                break

    def _parse_script(
        self, script: str, path: Path, repo_root: Path,
        base_line: int, symbols: list[Symbol],
        current_imports: dict[str, str],
    ) -> None:
        """Parse script content for imports and component definition."""
        rel_path = path.relative_to(repo_root)

        # Extract imports
        import_pattern = re.compile(
            r"import\s+(?:(\w+)|{\s*([^}]+)\s*})\s+from\s+['\"]([^'\"]+)['\"]",
            re.MULTILINE,
        )

        for _line_offset, line in enumerate(script.split("\n")):
            for match in import_pattern.finditer(line):
                default_import = match.group(1)
                named_imports = match.group(2)
                import_path = match.group(3)

                # Track Vue component imports
                if import_path.endswith(".vue"):
                    if default_import:
                        current_imports[default_import] = import_path
                    if named_imports:
                        for name in named_imports.split(","):
                            name = name.strip()
                            if name and name[0].isupper():
                                current_imports[name] = import_path

        # NOTE: Methods and computed properties are NOT extracted here.

        # Extract props (Options API)
        props_array_match = re.search(r"props\s*:\s*\[", script)
        props_object_match = re.search(r"props\s*:\s*\{", script)

        if props_array_match:
            # Array syntax: props: ['title', 'message']
            bracket_start = props_array_match.end() - 1
            depth = 0
            i = bracket_start
            while i < len(script):
                if script[i] == "[":
                    depth += 1
                elif script[i] == "]":
                    depth -= 1
                    if depth == 0:
                        props_content = script[bracket_start:i + 1]
                        break
                i += 1
            else:
                props_content = ""  # pragma: no cover

            if props_content:
                line_num = base_line + script[:props_array_match.start()].count("\n")
                prop_pattern = re.compile(r"['\"](\w+)['\"]")
                for match in prop_pattern.finditer(props_content):
                    prop_name = match.group(1)
                    span = Span(
                        start_line=line_num,
                        start_col=0,
                        end_line=line_num,
                        end_col=len(prop_name),
                    )
                    # node.id and stable_id are minted together by the shared
                    # make_doc_symbol_ids helper (INV-dulah).
                    symbol_id, stable_id = make_doc_symbol_ids(
                        "vue", rel_path, "prop", prop_name,
                        span.start_line, span.end_line,
                    )

                    symbol = Symbol(
                        id=symbol_id,
                        stable_id=stable_id,
                        name=prop_name,
                        kind="prop",
                        language="vue",
                        path=str(rel_path),
                        span=span,
                        origin=PASS_ID,
                        signature=f"prop {prop_name}",
                        meta={"section": "props"},
                    )
                    symbols.append(symbol)

        elif props_object_match:
            # Object syntax: props: { title: String, message: { type: String } }
            props_content = _extract_braced_content(
                script, props_object_match.end() - 1
            )
            if props_content:
                line_num = base_line + script[:props_object_match.start()].count("\n")
                self._extract_prop_names(props_content, rel_path, line_num, symbols)

    def _extract_prop_names(
        self, props_content: str, rel_path: Path, line_num: int,
        symbols: list[Symbol],
    ) -> None:
        """Extract prop names from props object content.

        Only extracts top-level keys, not nested properties like type, default.
        """
        depth = 0
        i = 0
        key_start = None

        while i < len(props_content):
            char = props_content[i]

            if char == "{":
                depth += 1
                if depth == 1:
                    key_start = i + 1
            elif char == "}":
                depth -= 1
            elif depth == 1:
                if char == ":" and key_start is not None:
                    key_text = props_content[key_start:i].strip()
                    key_match = re.search(r"(\w+)\s*$", key_text)
                    if key_match:
                        prop_name = key_match.group(1)
                        span = Span(
                            start_line=line_num,
                            start_col=0,
                            end_line=line_num,
                            end_col=len(prop_name),
                        )
                        # node.id and stable_id are minted together by the
                        # shared make_doc_symbol_ids helper (INV-dulah).
                        symbol_id, stable_id = make_doc_symbol_ids(
                            "vue", rel_path, "prop", prop_name,
                            span.start_line, span.end_line,
                        )

                        symbol = Symbol(
                            id=symbol_id,
                            stable_id=stable_id,
                            name=prop_name,
                            kind="prop",
                            language="vue",
                            path=str(rel_path),
                            span=span,
                            origin=PASS_ID,
                            signature=f"prop {prop_name}",
                            meta={"section": "props"},
                        )
                        symbols.append(symbol)
                    key_start = None
                elif char == ",":
                    key_start = i + 1
            i += 1

    def _extract_template_content(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        symbols: list[Symbol], edges: list[Edge],
        current_imports: dict[str, str],
        execution_id: str,
    ) -> None:
        """Extract component usage from template element."""
        self._extract_template_node(node, path, repo_root, symbols, edges, current_imports, execution_id)

    def _extract_template_node(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        symbols: list[Symbol], edges: list[Edge],
        current_imports: dict[str, str],
        execution_id: str,
    ) -> None:
        """Recursively extract from template nodes."""
        if node.type == "element":
            self._process_element(node, path, repo_root, symbols, edges, current_imports, execution_id)
            for child in node.children:
                if child.type not in ("start_tag", "self_closing_tag"):
                    self._extract_template_node(child, path, repo_root, symbols, edges, current_imports, execution_id)
            return

        for child in node.children:
            self._extract_template_node(child, path, repo_root, symbols, edges, current_imports, execution_id)

    def _process_element(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        symbols: list[Symbol], edges: list[Edge],
        current_imports: dict[str, str],
        execution_id: str,
    ) -> None:
        """Process an element node."""
        for child in node.children:
            if child.type == "start_tag":
                self._process_tag(child, path, repo_root, symbols, edges, current_imports, execution_id)
                break
            elif child.type == "self_closing_tag":
                self._process_tag(child, path, repo_root, symbols, edges, current_imports, execution_id)
                break

    def _process_tag(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        symbols: list[Symbol], edges: list[Edge],
        current_imports: dict[str, str],
        execution_id: str,
    ) -> None:
        """Process a tag node (start_tag or self_closing_tag).

        ``execution_id`` is the pass's one AnalysisRun id, handed down from
        ``analyze``: an edge that minted a run id of its own here would join
        no run and fail the map's provenance cross-check on every component
        reference.
        """
        tag_name = ""
        directives: list[str] = []
        directive_values: list[str] = []
        handler_expressions: list[str] = []
        has_slot_attr = False

        for child in node.children:
            if child.type == "tag_name":
                tag_name = _get_node_text(child)
            elif child.type == "directive_attribute":
                for directive_text, value in _split_directive_attribute(
                    _get_node_text(child), _attribute_value(child),
                ):
                    if directive_text.startswith("@"):
                        directives.append(f"v-on:{directive_text[1:].split('=')[0]}")
                        directive_values.append(value)
                        handler_expressions.append(
                            _extract_handler_name(directive_text)
                        )
                    elif directive_text.startswith(":"):
                        directives.append(f"v-bind:{directive_text[1:].split('=')[0]}")
                        directive_values.append(value)
                        handler_expressions.append("")
                    elif directive_text.startswith("v-"):
                        directives.append(directive_text.split("=")[0])
                        directive_values.append(value)
                        if directive_text.startswith("v-on"):
                            handler_expressions.append(
                                _extract_handler_name(directive_text)
                            )
                        else:
                            handler_expressions.append("")
            elif child.type == "attribute":
                attr_name = ""
                for attr_child in child.children:
                    if attr_child.type == "attribute_name":
                        attr_name = _get_node_text(attr_child)
                        break
                if attr_name == "slot":
                    has_slot_attr = True

        if not tag_name:
            return  # pragma: no cover

        rel_path = path.relative_to(repo_root)
        line = node.start_point[0] + 1
        # The elements this tag sits inside: the scope chain of its
        # directives and slots (WI-tusad).
        enclosing = _enclosing_elements(node)

        is_component = (
            tag_name[0].isupper()
            or (
                "-" in tag_name
                and tag_name.lower() not in HTML_ELEMENTS
                and tag_name.lower() not in VUE_BUILTINS
            )
        )

        if is_component:
            import_path = current_imports.get(tag_name, "")
            if not import_path and "-" in tag_name:
                pascal_name = "".join(
                    word.capitalize() for word in tag_name.split("-")
                )
                import_path = current_imports.get(pascal_name, "")

            # A component reference is an imports Edge, not a per-reference
            # Symbol (that would leak the dst kind of the Edge; audit-findings
            # 0011, Cluster F). Its src is the source-file id; the component
            # name and source path are in Edge.meta. The Edge is emitted
            # unconditionally — when import_path is empty (unresolved local
            # reference), dst is a 5-part dangling component id so the
            # relationship keeps representation in the graph. See WI-vobiv
            # for dst-id discipline.
            if import_path:
                # A relative import of a file in the tree ends on that
                # file's node; an aliased or missing one keeps the dangling
                # component id for the Vue component linker to resolve.
                component_name_from_path = Path(import_path).stem or tag_name
                formatted_dst = file_reference_dst(
                    "vue", path, rel_path.as_posix(), import_path,
                ) or f"vue:{import_path}:0-0:{component_name_from_path}:component"
            else:
                formatted_dst = f"vue:component:{tag_name}:0-0:{tag_name}:component"
            edge = Edge.create(
                src=make_file_id("vue", str(rel_path)),
                dst=formatted_dst,
                edge_type="imports",
                line=line,
                origin=PASS_ID,
                origin_run_id=execution_id,
                evidence_type="import",
                # ADR-0039: the component reference is certain, so it
                # derives the import base; an unimported tag names no import
                # and is unresolved (ADR-0037).
                is_resolved=bool(import_path),
                meta={
                    "import_path": import_path,
                    "source_path": str(rel_path),
                    "component_name": tag_name,
                    "directives": directives,
                    "has_slot_attr": has_slot_attr,
                },
            )
            edges.append(edge)

        # Record directives
        for i, directive in enumerate(directives):
            directive_name = directive.split(":")[0] if ":" in directive else directive
            span = Span(
                start_line=line,
                start_col=node.start_point[1],
                end_line=node.end_point[0] + 1,
                end_col=node.end_point[1],
            )
            # node.id and stable_id are minted together by the shared
            # make_doc_symbol_ids helper (INV-dulah).
            # The bound expression tells two same directives on sibling
            # elements apart (``<p v-if="loading">`` / ``<p v-if="error">``).
            # It is code, so it is hashed in canonical spacing (WI-radim):
            # ``tab  ===  'a'`` is ``tab === 'a'``; a string keeps its spaces.
            # The name is the string both ids are minted from: the element
            # and the directive (``button:v-on:click``). The id's name slot
            # is then the sanitized name (ADR-0036 Ruling 1).
            bound = directive_values[i]
            directive_symbol_name = f"{tag_name}:{directive}"
            symbol_id, stable_id = make_doc_symbol_ids(
                "vue", rel_path, "directive", directive_symbol_name,
                span.start_line, span.end_line,
                scope=[*enclosing, f"={layout_free(bound)}"] if bound else enclosing,
            )

            meta: dict[str, str | bool] = {
                "element": tag_name,
                "directive_type": directive_name,
            }
            handler = handler_expressions[i] if i < len(handler_expressions) else ""
            if handler:
                meta["handler_expression"] = handler

            symbol = Symbol(
                id=symbol_id,
                stable_id=stable_id,
                name=directive_symbol_name,
                kind="directive",
                language="vue",
                path=str(rel_path),
                span=span,
                origin=PASS_ID,
                signature=directive,
                meta=meta,
            )
            symbols.append(symbol)

        # Check for slot elements
        if tag_name == "slot":
            slot_name = "default"
            for child in node.children:
                if child.type == "attribute":
                    attr_name = ""
                    attr_value = ""
                    for attr_child in child.children:
                        if attr_child.type == "attribute_name":
                            attr_name = _get_node_text(attr_child)
                        elif attr_child.type == "quoted_attribute_value":
                            attr_value = _get_node_text(attr_child).strip("\"'")
                    if attr_name == "name" and attr_value:
                        slot_name = attr_value

            span = Span(
                start_line=line,
                start_col=node.start_point[1],
                end_line=node.end_point[0] + 1,
                end_col=node.end_point[1],
            )
            # node.id and stable_id are minted together by the shared
            # make_doc_symbol_ids helper (INV-dulah).
            symbol_id, stable_id = make_doc_symbol_ids(
                "vue", rel_path, "slot", slot_name,
                span.start_line, span.end_line, scope=enclosing,
            )

            symbol = Symbol(
                id=symbol_id,
                stable_id=stable_id,
                name=slot_name,
                kind="slot",
                language="vue",
                path=str(rel_path),
                span=span,
                origin=PASS_ID,
                signature=f"<slot name=\"{slot_name}\">" if slot_name != "default" else "<slot>",
                meta={"is_default": slot_name == "default"},
            )
            symbols.append(symbol)

    def _extract_style_info(
        self, node: "tree_sitter.Node", path: Path, repo_root: Path,
        symbols: list[Symbol],
    ) -> None:
        """Extract style section info."""
        rel_path = path.relative_to(repo_root)
        line = node.start_point[0] + 1

        is_scoped = False
        is_module = False
        lang = "css"

        for child in node.children:
            if child.type == "start_tag":
                for attr in child.children:
                    if attr.type == "attribute":
                        attr_name = ""
                        attr_value = ""
                        for attr_child in attr.children:
                            if attr_child.type == "attribute_name":
                                attr_name = _get_node_text(attr_child)
                            elif attr_child.type == "quoted_attribute_value":
                                attr_value = _get_node_text(attr_child).strip("\"'")
                        if attr_name == "scoped":
                            is_scoped = True
                        elif attr_name == "module":
                            is_module = True
                        elif attr_name == "lang" and attr_value:
                            lang = attr_value
                break

        span = Span(
            start_line=line,
            start_col=node.start_point[1],
            end_line=node.end_point[0] + 1,
            end_col=node.end_point[1],
        )
        # node.id and stable_id are minted together by the shared
        # make_doc_symbol_ids helper (INV-dulah).
        # A component may have several <style> blocks (a global one and a
        # scoped one); their attributes tell them apart.
        signature = _build_style_signature(is_scoped, is_module, lang)
        symbol_id, stable_id = make_doc_symbol_ids(
            "vue", rel_path, "style_block", "style",
            span.start_line, span.end_line, scope=[signature],
        )

        symbol = Symbol(
            id=symbol_id,
            stable_id=stable_id,
            name="style",
            kind="style_block",
            language="vue",
            path=str(rel_path),
            span=span,
            origin=PASS_ID,
            signature=signature,
            meta={
                "is_scoped": is_scoped,
                "is_module": is_module,
                "lang": lang,
            },
        )
        symbols.append(symbol)


_analyzer = VueAnalyzer()


def is_vue_tree_sitter_available() -> bool:
    """Check if tree-sitter-vue is available."""
    return _analyzer._check_grammar_available()


# ADR-0057 §10 (WI-hohuh): the ``javascript`` analyzer also claims ``vue``
# (it parses the <script> block); this one reads the template. Disjoint by
# construction and declared so — see js_ts.py's registration.
@register_analyzer("vue", merge=MergeDisjoint(partners=("javascript",)))
def analyze_vue(repo_root: Path) -> AnalysisResult:
    """Analyze Vue component files in a repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult containing extracted symbols and edges
    """
    return _analyzer.analyze(repo_root)
