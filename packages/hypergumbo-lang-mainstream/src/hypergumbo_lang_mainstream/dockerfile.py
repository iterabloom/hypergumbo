# SPDX-License-Identifier: AGPL-3.0-or-later
"""Dockerfile analysis pass using tree-sitter.

This analyzer uses tree-sitter to parse Dockerfiles and extract:
- Build stages (FROM ... AS name)
- Base images
- Exposed ports (EXPOSE)
- Environment variables (ENV)
- Build arguments (ARG)
- Multi-stage build dependencies (COPY --from)

If tree-sitter-language-pack is not installed, the analyzer
gracefully degrades and returns an empty result.

How It Works
------------
1. Check if tree-sitter-language-pack is available
2. If not available, return skipped result (not an error)
3. Single-pass analysis: parse each file once and, in the same AST
   traversal, extract stages/ports/env/arg symbols and the stage links
   that become ``depends_on`` edges for FROM-another-stage (evidence_type
   ``dockerfile_from``) and COPY --from (evidence_type
   ``dockerfile_copy_from``), drawn in file order on a stage registry
   filled as the files are taken.

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Uses tree-sitter-language-pack's grammar: tree-sitter-dockerfile has wheels for two
  platforms and no source archive, so elsewhere (Linux on ARM, an Intel Mac) nothing
  could be installed
- The stage registry persists across files within the single pass, allowing COPY --from / base-image references to resolve to stages defined in other Dockerfiles. A file's symbols and links read only the file (forked workers may read them), and the links are drawn in the parent, in file order.
- Container-specific: stages, ports, env vars are first-class symbols
- Identity (ADR-0035, WI-tusad): every symbol mints
  ``overload_arity.scoped_stable_id`` with its build stage as the scope
  chain (an ``ARG``/``ENV``/``EXPOSE`` before the first ``FROM`` has none).
  The same ``ARG VERSION`` in two stages is two symbols, and the floor key
  ``(kind, path, name)`` nulled both. An unnamed stage is named by its
  ordinal (``0``, ``1``), so deleting an earlier unnamed stage renames it.
- One Symbol per variable per stage (WI-dabug): a re-declared ``ENV`` or
  ``ARG`` in one stage is the same variable, so it is one Symbol at its
  first declaration, as a bash export is (WI-nasil); every pair of
  ``ENV A=1 B=2`` is a variable.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Iterator, Optional

from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import AnalysisRun, Edge, NodeId, PASS_VERSION, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult, TreeSitterAnalyzer, file_outcome, files_in_workers, find_child_by_type,
    iter_tree, make_symbol_id, node_text,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import scoped_stable_id
from hypergumbo_core.pass_silence import DEPENDENCY_UNAVAILABLE

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("dockerfile")


def find_dockerfiles(repo_root: Path) -> Iterator[Path]:
    """Yield all Dockerfiles in the repository."""
    # Common Dockerfile patterns
    patterns = [
        "Dockerfile",
        "Dockerfile.*",
        "dockerfile",
        "dockerfile.*",
        "*.dockerfile",
    ]
    seen: set[Path] = set()
    for pattern in patterns:
        for f in find_files(repo_root, [pattern]):
            if f not in seen:
                seen.add(f)
                yield f



def _make_edge_id(src: str, dst: str, edge_type: str) -> str:
    """Generate deterministic edge ID."""
    content = f"{edge_type}:{src}:{dst}"
    return f"edge:sha256:{hashlib.sha256(content.encode()).hexdigest()[:16]}"


def _extract_image_name(node: "tree_sitter.Node", source: bytes) -> str:
    """Extract image name from image_spec node."""
    image_spec = find_child_by_type(node, "image_spec")
    if image_spec:
        # Get the full image spec including tag
        name_node = find_child_by_type(image_spec, "image_name")
        tag_node = find_child_by_type(image_spec, "image_tag")
        if name_node:
            name = node_text(name_node, source)
            if tag_node:
                tag = node_text(tag_node, source)
                return name + tag
            return name
    return ""  # pragma: no cover


def _extract_stage_alias(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract AS alias from FROM instruction."""
    alias_node = find_child_by_type(node, "image_alias")
    if alias_node:
        return node_text(alias_node, source)
    return None


def _extract_copy_from(node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract --from=stage from COPY instruction."""
    for child in node.children:
        if child.type == "param":
            param_text = node_text(child, source)
            if param_text.startswith("--from="):
                return param_text[7:]  # Strip "--from="
    return None  # pragma: no cover - COPY without --from


def _extract_env_name(env_pair_node: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract variable name from env_pair node."""
    for child in env_pair_node.children:
        if child.type == "unquoted_string":
            return node_text(child, source)
    return None  # pragma: no cover


def _extract_arg_name(arg_instruction: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """Extract ARG name from arg_instruction node.

    The grammar parses 'ARG NAME=value' as:
    - ARG: 'ARG'
    - unquoted_string: 'NAME'
    - =: '='
    - unquoted_string: 'value'

    So the first unquoted_string is the name.
    """
    for child in arg_instruction.children:
        if child.type == "unquoted_string":
            return node_text(child, source)
    return None  # pragma: no cover


#: One step of the stage links a Dockerfile asks for, in the order of its
#: instructions (:func:`_link_stages`): ``("stage", name, stage_id, line)``
#: registers a stage under its lower-cased name, ``("from", image, stage_id,
#: line)`` is a ``FROM`` of that stage naming an image, ``("copy", stage,
#: stage_id, line)`` a ``COPY --from`` in that stage (none before the file's
#: first stage: such a copy links nothing).
_StageStep = tuple[str, str, NodeId, int]


def _dockerfile_tree_symbols(
    root_node: "tree_sitter.Node",
    source: bytes,
    rel_path: str,
    symbols: list[Symbol],
    steps: list[_StageStep],
    stage_counter: list[int],
) -> None:
    """Process Dockerfile AST tree to extract symbols, and the stage links
    it asks for (``steps``) that :func:`_link_stages` turns into edges.

    The links are kept apart because a ``FROM`` or ``COPY --from`` may name a
    stage of another Dockerfile, read before this one: the stage registry
    is the run's, and filled in file order, while a file's symbols read only
    the file (and so may be read in a forked worker).

    Uses iterative traversal to avoid RecursionError on deeply nested code.

    Args:
        root_node: Root tree-sitter node to process
        source: Source file bytes
        rel_path: Relative path to file
        symbols: List to append symbols to
        steps: List to append the stage-link steps to
        stage_counter: Counter for unnamed stages (wrapped in list for mutability)
    """
    # The build stage an instruction belongs to: the scope chain of its id.
    current_stage: tuple[str, ...] = ()
    # WI-dabug: the (kind, name) pairs this stage already has a Symbol for.
    # A re-declared ENV / ARG is the same variable, so it is ONE Symbol at its
    # first declaration (WI-nasil's model for bash exports), per stage: a
    # FROM starts a new stage and an ENV does not cross it.
    declared_in_stage: set[tuple[str, str]] = set()
    for node in iter_tree(root_node):
        if node.type == "from_instruction":
            # Extract image name and optional alias
            image_name = _extract_image_name(node, source)
            stage_alias = _extract_stage_alias(node, source)

            stage_name = stage_alias if stage_alias else str(stage_counter[0])
            stage_counter[0] += 1
            current_stage = (stage_name,)
            declared_in_stage = set()

            start_line = node.start_point[0] + 1
            end_line = node.end_point[0] + 1
            symbol_id = make_symbol_id("dockerfile", rel_path, start_line, end_line, stage_name, "stage")

            sym = Symbol(
                id=symbol_id,
                stable_id=scoped_stable_id(
                    kind="stage", lang="dockerfile", path=rel_path, name=stage_name,
                ),
                shape_id=None,
                # ADR-0032: canonical_name dropped (was redundant with name=).
                fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                kind="stage",
                name=stage_name,
                path=rel_path,
                language="dockerfile",
                span=Span(
                    start_line=start_line,
                    end_line=end_line,
                    start_col=node.start_point[1],
                    end_col=node.end_point[1],
                ),
                origin=PASS_ID,
                meta={"base_image": image_name} if image_name else None,
            )
            symbols.append(sym)
            steps.append(("stage", stage_name.lower(), symbol_id, start_line))

            # A depends_on edge if this FROM references another stage
            if image_name:
                steps.append(("from", image_name.lower(), symbol_id, start_line))

        elif node.type == "expose_instruction":
            # Extract exposed port
            port_node = find_child_by_type(node, "expose_port")
            if port_node:
                port_value = node_text(port_node, source)
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("dockerfile", rel_path, start_line, end_line, port_value, "exposed_port")

                sym = Symbol(
                    id=symbol_id,
                    stable_id=scoped_stable_id(
                        kind="exposed_port", lang="dockerfile", path=rel_path, name=port_value,
                        scope=current_stage,
                    ),
                    shape_id=None,
                    # ADR-0032: canonical_name dropped (was redundant with name=).
                    fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                    kind="exposed_port",
                    name=port_value,
                    path=rel_path,
                    language="dockerfile",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                symbols.append(sym)

        elif node.type == "env_instruction":
            # Every pair of the instruction is a variable (``ENV A=1 B=2``;
            # the legacy ``ENV A 1`` parses as one pair too).
            for env_pair in (c for c in node.children if c.type == "env_pair"):
                var_name = _extract_env_name(env_pair, source)
                if var_name and ("env_var", var_name) not in declared_in_stage:
                    declared_in_stage.add(("env_var", var_name))
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    symbol_id = make_symbol_id("dockerfile", rel_path, start_line, end_line, var_name, "env_var")

                    sym = Symbol(
                        id=symbol_id,
                        stable_id=scoped_stable_id(
                            kind="env_var", lang="dockerfile", path=rel_path, name=var_name,
                            scope=current_stage,
                        ),
                        shape_id=None,
                        # ADR-0032: canonical_name dropped (was redundant with name=).
                        fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                        kind="env_var",
                        name=var_name,
                        path=rel_path,
                        language="dockerfile",
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                    )
                    symbols.append(sym)

        elif node.type == "arg_instruction":
            # Extract build argument
            arg_name = _extract_arg_name(node, source)
            if arg_name and ("build_arg", arg_name) not in declared_in_stage:
                declared_in_stage.add(("build_arg", arg_name))
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                symbol_id = make_symbol_id("dockerfile", rel_path, start_line, end_line, arg_name, "build_arg")

                sym = Symbol(
                    id=symbol_id,
                    stable_id=scoped_stable_id(
                        kind="build_arg", lang="dockerfile", path=rel_path, name=arg_name,
                        scope=current_stage,
                    ),
                    shape_id=None,
                    # ADR-0032: canonical_name dropped (was redundant with name=).
                    fingerprint=None,  # WI-vudul: central stamp_symbol_fingerprints owns this (was dead bare-hex)
                    kind="build_arg",
                    name=arg_name,
                    path=rel_path,
                    language="dockerfile",
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                )
                symbols.append(sym)

        elif node.type == "copy_instruction":
            # Check for --from=stage dependency
            from_stage = _extract_copy_from(node, source)
            if from_stage:
                # Find current stage (last one added)
                current_stage_id = None
                for sym in reversed(symbols):
                    if sym.kind == "stage" and sym.path == rel_path:
                        current_stage_id = sym.id
                        break

                start_line = node.start_point[0] + 1
                if current_stage_id:
                    steps.append(("copy", from_stage.lower(), current_stage_id, start_line))


def _link_stages(
    steps: list[_StageStep],
    stage_registry: dict[str, str],
    edges: list[Edge],
    *,
    run_id: str,
) -> None:
    """The ``depends_on`` edges of one Dockerfile's stage links
    (:func:`_dockerfile_tree_symbols`), on the registry of the stages of
    every file before it and of this file so far, which it adds this
    file's stages to: a ``FROM`` of a stage registered by then (``FROM base
    AS app``, evidence ``dockerfile_from``), and a ``COPY --from`` of one
    within a stage (evidence ``dockerfile_copy_from``)."""
    for step, name, stage_id, line in steps:
        if step == "stage":
            stage_registry[name] = stage_id
        elif step == "from":
            if name in stage_registry:
                edges.append(Edge.create(
                    src=stage_id,
                    dst=stage_registry[name],
                    edge_type="depends_on",
                    line=line,
                    origin=PASS_ID,
                    evidence_type="dockerfile_from",
                    origin_run_id=run_id,
                    meta={"ref_construct": "dockerfile_stage"},
                ))
        elif stage_id and name in stage_registry:
            edges.append(Edge.create(
                src=stage_id,
                dst=stage_registry[name],
                edge_type="depends_on",
                line=line,
                origin=PASS_ID,
                evidence_type="dockerfile_copy_from",
                origin_run_id=run_id,
            ))


#: What one Dockerfile gives (``DockerfileAnalyzer.analyze``): its symbols
#: and stage links, whether it was parsed, and the warning of a file whose
#: processing raised (``None`` otherwise).
_DockerfileOutcome = tuple[list[Symbol], list[_StageStep], bool, Optional[str]]


class DockerfileAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based Dockerfile analyzer.

    Uses tree-sitter to parse Dockerfiles and extract build stages,
    base images, exposed ports, environment variables, build arguments, and
    multi-stage build dependencies (COPY --from).

    Overrides ``analyze`` because Dockerfile uses a single-pass approach: both
    symbols and ``depends_on`` edges (FROM-stage and COPY --from) are extracted together since
    stage references need the stage registry built during the same pass.
    """

    lang = "dockerfile"
    file_patterns: ClassVar[list[str]] = ["Dockerfile", "Dockerfile.*", "*.dockerfile"]
    #: ``analyze`` shares its files among forked workers.
    own_loop_in_workers: ClassVar[bool] = True
    language_pack_name = "dockerfile"

    def analyze(
        self,
        repo_root: Path,
        max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Run Dockerfile analysis with single-pass symbol+edge extraction."""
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
        stage_registry: dict[str, str] = {}

        dockerfile_files = list(find_dockerfiles(repo_root))

        def file_of(dockerfile_path: Path) -> _DockerfileOutcome:
            """One file's symbols and stage links, whether it was parsed,
            and the warning of a file whose processing raised. A file that
            raised keeps what it found before, as the serial loop that added
            to the run's lists in place kept it."""
            file_symbols: list[Symbol] = []
            steps: list[_StageStep] = []
            analyzed = False
            try:
                rel_path = str(dockerfile_path.relative_to(repo_root))
                source = dockerfile_path.read_bytes()
                tree = parser.parse(source)
                analyzed = True

                # Reset stage counter for each file
                stage_counter = [0]

                _dockerfile_tree_symbols(
                    tree.root_node, source, rel_path, file_symbols, steps, stage_counter,
                )

            except MemoryError:
                raise  # the machine's, not the file's: the run stops (cli: exit 75)
            except Exception as e:  # pragma: no cover
                run.record_failed_file(str(dockerfile_path.relative_to(repo_root)), f"{type(e).__name__}: {e}")  # pragma: no cover
                return file_symbols, steps, analyzed, f"Failed to parse {dockerfile_path}: {e}"  # pragma: no cover
            return file_symbols, steps, analyzed, None

        # A file's symbols read only the file, so forked workers may share
        # the files out (``files_in_workers``); they are added in file order,
        # and each file's stage links are drawn here, on the stages of the
        # files before it, as the serial loop drew them. With max_files the
        # loop stops early, and runs serially.
        outcomes = files_in_workers(dockerfile_files, file_of, run) if max_files is None else None
        for index, dockerfile_path in enumerate(dockerfile_files):
            if max_files is not None and files_analyzed >= max_files:
                break  # pragma: no cover

            file_symbols, steps, analyzed, warning = file_outcome(
                outcomes, index, dockerfile_path, file_of, run,
            )
            symbols.extend(file_symbols)
            _link_stages(steps, stage_registry, edges, run_id=run.execution_id)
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


_analyzer = DockerfileAnalyzer()


def is_dockerfile_tree_sitter_available() -> bool:
    """Check if tree-sitter with Dockerfile grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("dockerfile")
def analyze_dockerfiles(repo_root: Path) -> AnalysisResult:
    """Analyze Dockerfiles in the repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult with symbols and edges
    """
    return _analyzer.analyze(repo_root)
