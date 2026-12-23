# SPDX-License-Identifier: AGPL-3.0-or-later
"""XML configuration analysis pass using tree-sitter-xml.

This analyzer parses XML configuration files and extracts:
- Maven POM files (``pom.xml``, ``settings.xml``, or any XML mentioning
  ``maven.apache.org``): project identity, dependencies, ``<mainClass>``
  entry points (emitted as ``defines_target`` edges)
- Android Manifest: activities, services, receivers, providers (all
  emitted as ``kind="component"`` symbols with ``meta["component_type"]``;
  intent-filter actions/categories are recorded on the component's meta),
  plus ``uses-permission`` entries as ``kind="permission"`` symbols

Other XML shapes (Android layouts, generic XML configuration) are
intentionally not extracted — too noisy relative to the signal.

If the XML grammar (from tree-sitter-language-pack) is not installed,
the analyzer gracefully degrades and returns a skipped result.

How It Works
------------
1. Check if the XML grammar is available (via tree-sitter-language-pack)
2. If not available, return skipped result (not an error)
3. Detect XML file type (Maven, Android, generic)
4. Parse and extract type-specific information
5. Create symbols for projects, dependencies, components, permissions
6. Create edges for Maven dependencies (``depends_on``) and
   ``<mainClass>`` entry points (``defines_target``); the Android
   manifest yields symbols only. A ``<mainClass>`` edge ends on the class's
   source file of the tree (``src/main/java`` beside the pom first; that
   path is ``meta.target_path``, which the build-target linker reads), else
   on an ``edge_target.external_target`` stand-in for the class; it was the
   bare path, no id (WI-tatop). A pom with no ``artifactId`` draws it from
   the file's node.

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Maven pom.xml: Extract dependency graph for supply chain analysis
- Android: Extract declared components and permissions
- Intent-filters reveal app entry points and capabilities
- Useful for mobile app analysis and Java/Kotlin build systems
- Identity (ADR-0035, WI-tusad): Android permissions and components mint
  ``overload_arity.declared_arity_stable_id`` over their short name and
  their fully-qualified name (``android.permission.CAMERA``,
  ``com.demo.MainActivity``), so two permissions or components that share a
  short name hash apart; a Maven dependency, named by its artifactId, mints
  ``overload_arity.scoped_table_stable_id`` scoped by its groupId, so ``a:x``
  and ``b:x`` hash apart (INV-punig, scheme v9); Maven modules keep the
  backstop's table formula
"""
from __future__ import annotations

import hashlib
import posixpath
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.analyze.edge_target import external_target, in_tree_file_id
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import AnalysisRun, Edge, NodeId, PASS_VERSION, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    TreeSitterAnalyzer,
    file_outcome,
    files_in_workers,
    make_file_id,
    make_symbol_id,
    node_text,
    sanitize_id_name_segment,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import declared_arity_stable_id, scoped_table_stable_id
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("xml")

# XML file extensions and patterns
XML_EXTENSIONS = ["*.xml"]

# Maven-specific files
MAVEN_FILES = {"pom.xml", "settings.xml"}

# Android-specific patterns
ANDROID_MANIFEST = "AndroidManifest.xml"


def find_xml_files(repo_root: Path) -> Iterator[Path]:
    """Yield all XML files in the repository."""
    yield from find_files(repo_root, XML_EXTENSIONS)


def _make_edge_id(src: str, dst: str, edge_type: str) -> str:
    """Generate deterministic edge ID."""
    content = f"{edge_type}:{src}:{dst}"
    return f"edge:sha256:{hashlib.sha256(content.encode()).hexdigest()[:16]}"


def _get_element_name(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Get the tag name from an element node."""
    for child in node.children:
        if child.type == "STag":
            for sub in child.children:
                if sub.type == "Name":
                    return node_text(sub, source)
        elif child.type == "EmptyElemTag":
            for sub in child.children:
                if sub.type == "Name":
                    return node_text(sub, source)
    return None  # pragma: no cover - element must have a name


def _get_attribute(node: "tree_sitter.Node", source: bytes, attr_name: str) -> Optional[str]:
    """Get attribute value from an element node."""
    for child in node.children:
        if child.type in ("STag", "EmptyElemTag"):
            for sub in child.children:
                if sub.type == "Attribute":
                    name_node = None
                    value_node = None
                    for attr_child in sub.children:
                        if attr_child.type == "Name":
                            name_node = attr_child
                        elif attr_child.type == "AttValue":
                            value_node = attr_child
                    if name_node and value_node:
                        name = node_text(name_node, source)
                        # Handle both plain name and namespace:name
                        if name == attr_name or name.endswith(":" + attr_name):
                            # Remove quotes from value
                            value = node_text(value_node, source)
                            if value.startswith('"') and value.endswith('"'):
                                return value[1:-1]
                            elif value.startswith("'") and value.endswith("'"):  # pragma: no cover - rare
                                return value[1:-1]  # pragma: no cover - rare
                            return value  # pragma: no cover
    return None  # pragma: no cover - attribute not found


def _get_text_content(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Get text content from an element's content node."""
    for child in node.children:
        if child.type == "content":
            for sub in child.children:
                if sub.type == "CharData":
                    text = node_text(sub, source).strip()
                    if text:
                        return text
    return None  # pragma: no cover - empty content


def _find_child_elements(node: "tree_sitter.Node", source: bytes, tag_name: str) -> list:
    """Find direct child elements with the given tag name."""
    results = []
    for child in node.children:
        if child.type == "content":
            for sub in child.children:
                if sub.type == "element":
                    elem_name = _get_element_name(sub, source)
                    if elem_name == tag_name:
                        results.append(sub)
    return results


def _process_maven_dependency(
    dep_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    symbols: list[Symbol],
    edges: list[Edge],
    project_id: Optional[NodeId],
    *,
    run_id: str,
) -> None:
    """Extract Maven dependency information."""
    group_id = None
    artifact_id = None
    version = None
    scope = None

    for child in dep_node.children:
        if child.type == "content":
            for sub in child.children:
                if sub.type == "element":
                    elem_name = _get_element_name(sub, source)
                    if elem_name == "groupId":
                        group_id = _get_text_content(sub, source)
                    elif elem_name == "artifactId":
                        artifact_id = _get_text_content(sub, source)
                    elif elem_name == "version":
                        version = _get_text_content(sub, source)
                    elif elem_name == "scope":
                        scope = _get_text_content(sub, source)

    if group_id and artifact_id:
        start_line = dep_node.start_point[0] + 1
        end_line = dep_node.end_point[0] + 1
        dep_name = f"{group_id}:{artifact_id}"
        # ADR-0036 Ruling 1: the name slot is the sanitized Symbol.name, the
        # artifactId. The coordinate ``groupId:artifactId`` stays on
        # qualified_name and in meta (it sat in the slot; INV-dulah had folded
        # its colon). Two dependencies sharing an artifactId differ in span.
        symbol_id = make_symbol_id(
            "xml", rel_path, start_line, end_line,
            sanitize_id_name_segment(artifact_id), "dependency",
        )

        meta = {"groupId": group_id, "artifactId": artifact_id}
        if version:
            meta["version"] = version
        if scope:
            meta["scope"] = scope

        sym = Symbol(
            id=symbol_id,
            # The groupId scopes the artifactId the symbol is named by
            # (INV-punig, scheme v9): ``a:x`` and ``b:x`` are two
            # dependencies, which the backstop's table key tied.
            stable_id=scoped_table_stable_id(
                kind="dependency", lang="xml", path=rel_path, name=artifact_id,
                scope=(group_id,),
            ),
            shape_id=None,
            qualified_name=dep_name,
            # ADR-0032: fingerprint stamped by central post-pass.
            kind="dependency",
            name=artifact_id,
            path=rel_path,
            language="xml",
            span=Span(
                start_line=start_line,
                end_line=end_line,
                start_col=dep_node.start_point[1],
                end_col=dep_node.end_point[1],
            ),
            origin=PASS_ID,
            meta=meta,
        )
        symbols.append(sym)

        # Create dependency edge from project to dependency
        if project_id:
            edge = Edge.create(
                src=project_id,
                dst=symbol_id,
                edge_type="depends_on",
                line=start_line,
                origin=PASS_ID,
                evidence_type="static",
                origin_run_id=run_id,
            )
            edges.append(edge)


def _java_class_to_path(class_name: str) -> str:
    """Convert a fully qualified Java class name to a file path.

    e.g. ``com.example.Main`` → ``com/example/Main.java``
    """
    return class_name.replace(".", "/") + ".java"


def _find_elements_recursive(
    node: "tree_sitter.Node", source: bytes, tag_name: str,
) -> list:
    """Find elements with the given tag name anywhere in the subtree."""
    results = []
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == "element":
            if _get_element_name(current, source) == tag_name:
                results.append(current)
        for child in current.children:
            if child.type in ("content", "element"):
                stack.append(child)
    return results


def _main_class_dst(
    file_path: Path, rel_path: str, class_name: str,
) -> tuple[str, str, bool]:
    """``(dst, target_path, in_tree)`` for a pom's ``<mainClass>``.

    The class's source file of the tree, looked up where Maven compiles it
    from (``src/main/java`` beside the pom), then beside the pom and at the
    root (the paths the build-target linker tried before): its file node,
    and that repository-relative path for ``meta.target_path``. A class the
    tree does not hold ends on a stand-in for the class
    (``edge_target.external_target``), with the path the class names. The
    dst was that bare path, no id (WI-tatop).
    """
    written = _java_class_to_path(class_name)
    pom_dir = posixpath.dirname(rel_path)
    candidates = [
        posixpath.join(pom_dir, "src/main/java", written),
        posixpath.join(pom_dir, written),
        written,
    ]
    for candidate in candidates:
        found = in_tree_file_id(file_path, rel_path, [candidate])
        if found is not None:
            return found, posixpath.normpath(candidate), True
    return external_target("java", class_name)[0], written, False


def _process_maven_pom(
    root: "tree_sitter.Node",
    source: bytes,
    file_path: Path,
    rel_path: str,
    symbols: list[Symbol],
    edges: list[Edge],
    *,
    run_id: str,
) -> None:
    """Process Maven pom.xml file."""
    # Find the project element
    project_node = None
    for child in root.children:
        if child.type == "element":
            if _get_element_name(child, source) == "project":
                project_node = child
                break

    if not project_node:  # pragma: no cover - no project element
        return  # pragma: no cover - no project element

    # Extract project identity
    group_id = None
    artifact_id = None
    version = None

    for elem in _find_child_elements(project_node, source, "groupId"):
        group_id = _get_text_content(elem, source)
    for elem in _find_child_elements(project_node, source, "artifactId"):
        artifact_id = _get_text_content(elem, source)
    for elem in _find_child_elements(project_node, source, "version"):
        version = _get_text_content(elem, source)

    # Create project symbol
    project_id = None
    if artifact_id:
        start_line = project_node.start_point[0] + 1
        end_line = project_node.end_point[0] + 1
        project_name = f"{group_id}:{artifact_id}" if group_id else artifact_id
        # ADR-0036 Ruling 1, as at the dependency site: the slot is the name.
        project_id = make_symbol_id(
            "xml", rel_path, start_line, end_line,
            sanitize_id_name_segment(artifact_id), "module",
        )

        meta = {"artifactId": artifact_id}
        if group_id:
            meta["groupId"] = group_id
        if version:
            meta["version"] = version

        sym = Symbol(
            id=project_id,
            stable_id=None,
            shape_id=None,
            qualified_name=project_name,
            # ADR-0032: fingerprint stamped by central post-pass.
            kind="module",
            name=artifact_id,
            path=rel_path,
            language="xml",
            span=Span(
                start_line=start_line,
                end_line=end_line,
                start_col=project_node.start_point[1],
                end_col=project_node.end_point[1],
            ),
            origin=PASS_ID,
            meta=meta,
        )
        symbols.append(sym)

    # Process dependencies
    for deps_elem in _find_child_elements(project_node, source, "dependencies"):
        for dep_elem in _find_child_elements(deps_elem, source, "dependency"):
            _process_maven_dependency(dep_elem, source, rel_path, symbols, edges, project_id, run_id=run_id)

    # Extract <mainClass> from plugin configurations.
    # Appears in maven-jar-plugin (archive/manifest/mainClass),
    # exec-maven-plugin (configuration/mainClass), and Spring Boot plugin.
    # A pom with no artifactId has no project symbol: the file's node.
    src_id = project_id or make_file_id("xml", rel_path)
    for main_class_elem in _find_elements_recursive(project_node, source, "mainClass"):
        class_name = _get_text_content(main_class_elem, source)
        if class_name:
            dst, target_path, in_tree = _main_class_dst(file_path, rel_path, class_name)
            line = main_class_elem.start_point[0] + 1
            edges.append(
                Edge.create(
                    src=src_id,
                    dst=dst,
                    edge_type="defines_target",
                    evidence_type="build_target_main",
                    line=line,
                    origin=PASS_ID,
                    origin_run_id=run_id,
                    is_resolved=in_tree,
                    # The build-target linker resolves the target by path.
                    meta={"target_path": target_path},
                )
            )


def _process_android_manifest(
    root: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    symbols: list[Symbol],
    edges: list[Edge],
) -> None:
    """Process Android AndroidManifest.xml file."""
    # Find manifest element
    manifest_node = None
    for child in root.children:
        if child.type == "element":
            if _get_element_name(child, source) == "manifest":
                manifest_node = child
                break

    if not manifest_node:  # pragma: no cover - no manifest element
        return  # pragma: no cover - no manifest element

    # Get package name
    package_name = _get_attribute(manifest_node, source, "package")

    # Process permissions
    for child in manifest_node.children:
        if child.type == "content":
            for sub in child.children:
                if sub.type == "element":
                    elem_name = _get_element_name(sub, source)

                    if elem_name == "uses-permission":
                        perm_name = _get_attribute(sub, source, "name")
                        if perm_name:
                            start_line = sub.start_point[0] + 1
                            end_line = sub.end_point[0] + 1
                            # Extract just the permission name
                            short_name = perm_name.split(".")[-1]
                            symbol_id = make_symbol_id("xml", rel_path, start_line, end_line, short_name, "permission")

                            sym = Symbol(
                                id=symbol_id,
                                stable_id=declared_arity_stable_id(
                                    kind="permission", lang="xml", path=rel_path,
                                    name=short_name, qualified_name=perm_name, arity=None,
                                ),
                                shape_id=None,
                                qualified_name=perm_name,
                                # ADR-0032: fingerprint stamped by central post-pass.
                                kind="permission",
                                name=short_name,
                                path=rel_path,
                                language="xml",
                                span=Span(
                                    start_line=start_line,
                                    end_line=end_line,
                                    start_col=sub.start_point[1],
                                    end_col=sub.end_point[1],
                                ),
                                origin=PASS_ID,
                                meta={"full_name": perm_name},
                            )
                            symbols.append(sym)

                    elif elem_name == "application":
                        _process_android_application(sub, source, rel_path, symbols, edges, package_name)


def _process_android_application(
    app_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    symbols: list[Symbol],
    edges: list[Edge],
    package_name: Optional[str],
) -> None:
    """Process Android application element."""
    for child in app_node.children:
        if child.type == "content":
            for sub in child.children:
                if sub.type == "element":
                    elem_name = _get_element_name(sub, source)

                    if elem_name in ("activity", "service", "receiver", "provider"):
                        component_name = _get_attribute(sub, source, "name")
                        if component_name:
                            # Resolve relative class name
                            if component_name.startswith(".") and package_name:
                                full_name = package_name + component_name
                            else:
                                full_name = component_name

                            exported = _get_attribute(sub, source, "exported")

                            start_line = sub.start_point[0] + 1
                            end_line = sub.end_point[0] + 1
                            # Use short name without package prefix
                            short_name = full_name.split(".")[-1]
                            # WI-lusoh: the kind slot is the kind; the element
                            # (activity / service / ...) is meta.component_type.
                            symbol_id = make_symbol_id("xml", rel_path, start_line, end_line, short_name, "component")

                            meta: dict = {"component_type": elem_name, "full_name": full_name}
                            if exported:
                                meta["exported"] = exported == "true"

                            # Check for intent-filters (indicates entry points)
                            intent_filters = _find_child_elements(sub, source, "intent-filter")
                            if intent_filters:
                                actions = []
                                categories = []
                                for intent_filter in intent_filters:
                                    for action_elem in _find_child_elements(intent_filter, source, "action"):
                                        action_name = _get_attribute(action_elem, source, "name")
                                        if action_name:
                                            actions.append(action_name)
                                    for cat_elem in _find_child_elements(intent_filter, source, "category"):
                                        cat_name = _get_attribute(cat_elem, source, "name")
                                        if cat_name:
                                            categories.append(cat_name)
                                if actions:
                                    meta["intent_actions"] = actions
                                if categories:
                                    meta["intent_categories"] = categories

                            sym = Symbol(
                                id=symbol_id,
                                stable_id=declared_arity_stable_id(
                                    kind="component", lang="xml", path=rel_path,
                                    name=short_name, qualified_name=full_name, arity=None,
                                ),
                                shape_id=None,
                                qualified_name=full_name,
                                # ADR-0032: fingerprint stamped by central post-pass.
                                # WI-razus: AndroidManifest.xml's activity /
                                # service / receiver / provider elements are
                                # all variants of the same source-language
                                # construct (a registered application
                                # component). Fold all four onto the
                                # canonical "component" kind; the original
                                # element name lives on
                                # meta["component_type"] (already populated
                                # above) and config-conventions.yaml uses
                                # meta_match to distinguish them. Routing
                                # Android <provider> through component+meta
                                # also keeps the existing canonical
                                # "provider" kind (Apex/Salesforce) cleanly
                                # disjoint.
                                kind="component",
                                name=short_name,
                                path=rel_path,
                                language="xml",
                                span=Span(
                                    start_line=start_line,
                                    end_line=end_line,
                                    start_col=sub.start_point[1],
                                    end_col=sub.end_point[1],
                                ),
                                origin=PASS_ID,
                                meta=meta,
                            )
                            symbols.append(sym)


def _detect_xml_type(path: Path, source: bytes) -> str:
    """Detect the type of XML file."""
    if path.name in MAVEN_FILES:
        return "maven"
    if path.name == ANDROID_MANIFEST:
        return "android_manifest"
    # Check for Android layout in res/layout directories
    if "/res/layout" in str(path) and path.suffix == ".xml":
        return "android_layout"  # pragma: no cover - layout not implemented
    # Check content for Maven namespace
    if b"maven.apache.org" in source:
        return "maven"
    # Check content for Android namespace
    if b"schemas.android.com" in source:  # pragma: no cover - namespace detection
        if b"<manifest" in source:  # pragma: no cover - namespace detection
            return "android_manifest"  # pragma: no cover - namespace detection
    return "generic"


#: What one XML file gives (``XmlAnalyzer.analyze``): its symbols and edges,
#: whether it was parsed, and the warning of a file whose processing raised
#: (``None`` otherwise).
_XmlFileOutcome = tuple[list[Symbol], list[Edge], bool, Optional[str]]


class XmlAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based XML configuration analyzer.

    Uses tree-sitter-language-pack for the XML grammar.
    Parses Maven pom.xml, Android Manifest, and other XML config files.
    Extracts dependencies, components, permissions, and relationships.

    Overrides ``analyze`` because XML uses a single-pass approach with
    per-file type detection (Maven, Android, generic) that determines
    which extraction logic to apply.
    """

    lang = "xml"
    file_patterns: ClassVar[list[str]] = ["*.xml"]
    #: ``analyze`` shares its files among forked workers.
    own_loop_in_workers: ClassVar[bool] = True
    language_pack_name = "xml"

    def analyze(
        self,
        repo_root: Path,
        max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Run XML analysis with per-file type detection.

        Each XML file is classified (Maven, Android, generic) and processed
        with type-specific extraction logic in a single pass.
        """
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

        xml_files = list(find_xml_files(repo_root))

        def file_of(xml_path: Path) -> _XmlFileOutcome:
            """One file's symbols and edges, whether it was parsed, and the
            warning of a file whose processing raised. A file that raised
            keeps what it found before, as the serial loop that added to the
            run's lists in place kept it."""
            file_symbols: list[Symbol] = []
            file_edges: list[Edge] = []
            analyzed = False
            try:
                rel_path = str(xml_path.relative_to(repo_root))
                source = xml_path.read_bytes()

                # Detect XML type
                xml_type = _detect_xml_type(xml_path, source)

                tree = parser.parse(source)
                analyzed = True

                # Process based on type
                if xml_type == "maven":
                    _process_maven_pom(
                        tree.root_node, source, xml_path, rel_path, file_symbols, file_edges,
                        run_id=run.execution_id,
                    )
                elif xml_type == "android_manifest":
                    _process_android_manifest(tree.root_node, source, rel_path, file_symbols, file_edges)
                # Generic XML and layouts are not extracted (too noisy)

            except MemoryError:
                raise  # the machine's, not the file's: the run stops (cli: exit 75)
            except Exception as e:  # pragma: no cover
                run.record_failed_file(str(xml_path.relative_to(repo_root)), f"{type(e).__name__}: {e}")  # pragma: no cover
                return file_symbols, file_edges, analyzed, f"Failed to parse {xml_path}: {e}"  # pragma: no cover
            return file_symbols, file_edges, analyzed, None

        # A file's symbols and edges read only the file (and whether the
        # files a pom names are on disk), so forked workers may share the
        # files out (``files_in_workers``); they are added in file order.
        # With max_files the loop stops early, and runs serially.
        outcomes = files_in_workers(xml_files, file_of, run) if max_files is None else None
        for index, xml_path in enumerate(xml_files):
            if max_files is not None and files_analyzed >= max_files:
                break  # pragma: no cover

            file_symbols, file_edges, analyzed, warning = file_outcome(
                outcomes, index, xml_path, file_of, run,
            )
            symbols.extend(file_symbols)
            edges.extend(file_edges)
            files_analyzed += analyzed
            if warning is not None:  # pragma: no cover - a file whose processing raised
                files_skipped += 1
                warnings_list.append(warning)

        run.files_analyzed = files_analyzed
        run.files_skipped = files_skipped
        run.duration_ms = int((_time.time() - start_time) * 1000)
        run.warnings = warnings_list

        return AnalysisResult(
            symbols=symbols,
            edges=edges,
            run=run,
        )


_analyzer = XmlAnalyzer()


def is_xml_tree_sitter_available() -> bool:
    """Check if tree-sitter with XML grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("xml")
def analyze_xml_files(repo_root: Path) -> AnalysisResult:
    """Analyze XML files in the repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult with symbols and edges
    """
    return _analyzer.analyze(repo_root)


# Convenience alias
analyze_xml = analyze_xml_files
