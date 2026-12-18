# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker: dependency for connecting manifest dependencies to code imports.

This linker creates depends_on_manifest edges between code import statements
and their corresponding dependency declarations in manifest files (Cargo.toml,
pyproject.toml).

How It Works
------------
1. Build a lookup table of dependencies from TOML symbols (kind="dependency")
2. Iterate through import edges from code analyzers
3. Extract the package/crate name from the import path
4. Match imports to dependencies, handling naming conventions:
   - Rust: hyphens in Cargo.toml become underscores in code (my-crate -> my_crate)
   - Python: match root package name for submodule imports (requests.adapters -> requests);
     a dotted distribution name (``ruamel.yaml``, ``zope.interface``) matches the
     import of that dotted module, the longest declared prefix first
     (``_dependency_candidates``)
5. When ONE manifest declares the name more than once (a runtime dependency
   that is also in an extra, a dev group or the build requirements; Cargo's
   ``[dependencies]`` and ``[dev-dependencies]``), keep one declaration of
   that manifest: the runtime one, else by role (``_one_per_manifest``). The
   order of the tables in the file does not decide.
   When several manifests declare the same name (monorepos), pick the one
   whose directory most tightly encloses the importing file
   (``_select_nearest_manifest_dep``, WI-timon). If the importer's path is
   unknown or under no candidate's directory, take the first candidate by
   id and mark the edge ambiguous.
6. Create depends_on_manifest edges linking importing file to dependency
   declaration — confidence 0.9, or 0.5 with
   ``meta["disambiguation_fallback"] = True`` when step 5 was ambiguous

Requirement diagnostics
-----------------------
The ``import_edges`` requirement counts only what step 3 can use --
third-party Rust/Python imports -- so the partial-requirement warning names
the manifests this linker actually reads (Cargo.toml, pyproject.toml) and stays
silent on repos whose imports are in other languages or only in their own code.
Excluded: Rust toolchain roots (``std``, ``core``, ...), catalogued Python
stdlib modules, imports the analyzer resolved to an in-repo symbol (a dst such
as ``python:src/pkg/b.py:1-1:file:file``), and Rust imports of the crate's own
modules or own package name (see ``_count_import_edges``). Mix, npm, go.mod and
Gradle/Maven declarations reach boundary nodes through ``DependencyManifest``
(``supply_chain``), not through this linker (WI-juzaj).

Why This Design
---------------
- Separate linker keeps language analyzers focused on their own language
- Post-hoc linking allows correlating data from multiple analysis passes
- Same pattern as JNI linker for cross-language/cross-file bridges
- Enables traceability from code usage back to manifest declarations
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from ..ir import AnalysisRun, Edge, PASS_VERSION, Symbol, make_pass_id
from .registry import LinkerContext, LinkerResult, LinkerRequirement, register_linker, always_on_unreviewed

PASS_ID = make_pass_id("dependency-linker")


@dataclass
class DependencyLinkResult:
    """Result of dependency linking."""

    edges: list[Edge] = field(default_factory=list)
    run: AnalysisRun | None = None


def _normalize_crate_name(name: str) -> str:
    """Normalize a Rust crate name for matching.

    Cargo.toml uses hyphens (my-crate) but Rust code uses underscores (my_crate).
    """
    return name.replace("-", "_")


def _extract_root_package(import_path: str) -> str | None:
    """Extract the root package name from an import path.

    Examples:
        rust:serde::Serialize:0-0:module:module -> serde
        python:requests.adapters:0-0:module:module -> requests
        python:flask:0-0:module:module -> flask
    """
    # Remove language prefix and metadata
    if import_path.startswith("rust:"):
        rest = import_path[5:]  # Remove "rust:"
        # Get the first component (crate name) before ::
        if "::" in rest:
            return rest.split("::")[0]
        # If no ::, take until the first :
        if ":" in rest:
            return rest.split(":")[0]
        return rest
    elif import_path.startswith("python:"):
        rest = import_path[7:]  # Remove "python:"
        # Get the first component before . or :
        if "." in rest:
            root = rest.split(".")[0]
        elif ":" in rest:
            root = rest.split(":")[0]
        else:
            root = rest
        return root
    return None


def _dependency_candidates(
    dep_lookup: dict[str, list[Symbol]], import_path: str,
) -> list[Symbol] | None:
    """The declarations an import edge's target names, or ``None``.

    A Python import of a dotted module first tries its dotted prefixes,
    longest first and down to two names: ``import ruamel.yaml.comments`` is
    the distribution ``ruamel.yaml`` (a namespace package's distribution is
    named by its dotted module; pyproject names it whole since WI-nitud).
    Otherwise, and for Rust, the import's root package
    (:func:`_extract_root_package`)."""
    root_pkg = _extract_root_package(import_path)
    if root_pkg is None:
        return None
    if import_path.startswith("python:"):
        parts = import_path[len("python:"):].split(":", 1)[0].split(".")
        for i in range(len(parts), 1, -1):
            dotted = dep_lookup.get(".".join(parts[:i]))
            if dotted:
                return dotted
    return dep_lookup.get(root_pkg)


def _build_dependency_lookup(
    toml_symbols: list[Symbol],
) -> dict[str, list[Symbol]]:
    """Build a lookup table from dependency names to their TOML symbols.

    Returns a dict mapping each normalized dependency name to a LIST of Symbols —
    one per declaration, so a manifest that declares the name in several
    tables contributes several (``_one_per_manifest`` keeps one). A monorepo commonly declares the
    same dependency (``rich``, ``pyyaml``) in several package manifests; keying to
    a single Symbol (last-writer-wins) misattributed every importer's
    ``depends_on_manifest`` edge to whichever manifest was processed last
    (WI-timon). ``link_dependencies`` disambiguates by nearest-enclosing manifest.
    Both original and normalized names are added for Rust crates.
    """
    lookup: dict[str, list[Symbol]] = {}

    for sym in toml_symbols:
        if sym.kind != "dependency":
            continue

        # Add original name
        lookup.setdefault(sym.name, []).append(sym)

        # For Rust crates, also add normalized name (hyphen -> underscore)
        if sym.path.endswith("Cargo.toml"):
            normalized = _normalize_crate_name(sym.name)
            if normalized != sym.name:
                lookup.setdefault(normalized, []).append(sym)

    return lookup


def _manifest_dir(manifest_path: str) -> str:
    """Directory containing a manifest; ``''`` for a repo-root manifest."""
    return manifest_path.rsplit("/", 1)[0] if "/" in manifest_path else ""


#: ``meta["dependency_scope"]`` values from the nearest to a runtime
#: dependency to the furthest. A declaration with no scope is the runtime one.
_SCOPE_RANK = {None: 0, "optional": 1, "dev": 2, "build": 3}


def _scope_rank(dep: Symbol) -> int:
    """How far a declaration's role is from a runtime dependency."""
    scope = (dep.meta or {}).get("dependency_scope")
    return _SCOPE_RANK.get(scope, len(_SCOPE_RANK))


def _one_per_manifest(candidates: list[Symbol]) -> list[Symbol]:
    """One declaration per manifest: its runtime one when it has one.

    A manifest can declare one package in several tables (``requests`` in
    ``[project].dependencies``, in an extra and in ``[build-system].requires``).
    Those are several declarations of ONE manifest, not the several manifests
    :func:`_select_nearest_manifest_dep` chooses among, and an import of the
    package is a use of the runtime declaration first. Without this the
    declaration that came first in the file was taken, so a ``[build-system]``
    table above ``[project]`` took the edge. Ties keep the first in input order.
    """
    kept: dict[str, Symbol] = {}
    for cand in candidates:
        held = kept.get(cand.path)
        if held is None or _scope_rank(cand) < _scope_rank(held):
            kept[cand.path] = cand
    return list(kept.values())


def _select_nearest_manifest_dep(
    candidates: list[Symbol], importing_path: str | None
) -> tuple[Symbol, bool]:
    """Pick the dependency Symbol whose manifest most tightly encloses the
    importing file (WI-timon).

    Returns ``(chosen_symbol, is_ambiguous_fallback)``. With a single candidate the
    choice is unambiguous. With several, the manifest whose directory is the
    LONGEST prefix of ``importing_path`` wins (a repo-root manifest, dir ``''``,
    encloses everything at length 0, so a nested package manifest beats it). When
    the importing path is unknown, or falls under no candidate's manifest dir,
    fall back to a DETERMINISTIC first-by-id (not the old input-order
    last-writer-wins) and mark the result ambiguous.

    Several declarations in one manifest are reduced to one first
    (:func:`_one_per_manifest`), so "several candidates" below always means
    several manifests.
    """
    candidates = _one_per_manifest(candidates)
    if len(candidates) == 1:
        return candidates[0], False

    if importing_path is not None:
        best: Symbol | None = None
        best_len = -1
        for cand in candidates:
            man_dir = _manifest_dir(cand.path)
            encloses = (
                man_dir == ""
                or importing_path == man_dir
                or importing_path.startswith(man_dir + "/")
            )
            if encloses and len(man_dir) > best_len:
                best_len = len(man_dir)
                best = cand
        if best is not None:
            return best, False

    return sorted(candidates, key=lambda c: c.id)[0], True


def link_dependencies(
    toml_symbols: list[Symbol],
    code_edges: list[Edge],
    code_symbols: list[Symbol],
) -> DependencyLinkResult:
    """Link code imports to manifest dependency declarations.

    Args:
        toml_symbols: Symbols from TOML analyzer (dependencies, packages, etc.)
        code_edges: Edges from code analyzers (imports, calls, etc.)
        code_symbols: Symbols from code analyzers (maps an import edge's src
            to its file path for nearest-manifest selection)

    Returns:
        DependencyLinkResult with depends_on_manifest edges.
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    edges: list[Edge] = []
    seen_pairs: set[tuple[str, str]] = set()

    # Build lookup table for dependencies (name -> list of per-manifest symbols)
    dep_lookup = _build_dependency_lookup(toml_symbols)

    if not dep_lookup:
        # No dependencies to link
        run.duration_ms = int((time.time() - start_time) * 1000)
        return DependencyLinkResult(edges=edges, run=run)

    # WI-timon: the importing file's path (from its code Symbol) drives the
    # nearest-enclosing-manifest disambiguation when a dependency name is
    # declared in more than one monorepo manifest.
    file_path_by_id: dict[str, str] = {s.id: s.path for s in code_symbols}

    # Process import edges
    for edge in code_edges:
        if edge.edge_type != "imports":
            continue

        # Look up the import's package in the dependency table (may span
        # several manifests)
        candidates = _dependency_candidates(dep_lookup, edge.dst)
        if not candidates:
            continue

        # Attribute to the manifest that most tightly encloses the importer.
        dep_sym, ambiguous = _select_nearest_manifest_dep(
            candidates, file_path_by_id.get(edge.src)
        )

        # Avoid duplicate edges for same file -> same dependency
        pair = (edge.src, dep_sym.id)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)

        # Create the link edge. An unambiguous nearest-manifest match is
        # confident (0.9); an ambiguous fallback (importer not resolvable to a
        # path, or under no candidate's manifest dir) carries the registered
        # ``disambiguation_fallback`` flag with its INV-zuhub contract
        # (confidence <= 0.5) so consumers can filter uncertain attributions.
        link_edge = Edge.create(
            src=edge.src,  # The file that imports
            dst=dep_sym.id,  # The dependency declaration in manifest
            edge_type="depends_on_manifest",
            line=edge.line,
            confidence=0.5 if ambiguous else 0.9,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            evidence_type="import_to_manifest",
            derived_from=[edge.src, dep_sym.id, edge.id],
            meta={"disambiguation_fallback": True} if ambiguous else None,
        )
        edges.append(link_edge)

    run.duration_ms = int((time.time() - start_time) * 1000)

    return DependencyLinkResult(edges=edges, run=run)


# =============================================================================
# Linker Registry Integration
# =============================================================================


def _get_toml_symbols(ctx: LinkerContext) -> list[Symbol]:
    """Extract TOML symbols (dependencies) from context."""
    return [s for s in ctx.symbols if s.language == "toml"]


def _count_toml_dependencies(ctx: LinkerContext) -> int:
    """Count available TOML dependency symbols for requirement check."""
    return sum(1 for s in ctx.symbols if s.language == "toml" and s.kind == "dependency")


#: Rust crate roots that ship with the toolchain or name the current crate;
#: no Cargo.toml ever declares them, so they can never be linked.
_RUST_NON_DEPENDENCY_ROOTS = frozenset({"std", "core", "alloc", "crate", "self", "super"})

#: Rust file stems that name a crate root (``main``/``lib``), a directory
#: module's body (``mod``) or a build script, never a module of that name.
_RUST_NON_MODULE_STEMS = frozenset({"main", "lib", "mod", "build"})


def _rust_first_party_roots(ctx: LinkerContext) -> set[str]:
    """Names a Rust ``use`` path can start with and still mean this repo's code.

    The analyzer resolves a ``use`` rooted at ``crate`` / ``self`` / ``super``
    or at an in-tree crate's name to the module file (WI-rilof), and such an
    edge is already skipped as first-party by its in-repo dst. A bare
    2018-edition ``use util::helper`` beside ``mod util;`` still reaches here
    as ``rust:util::helper:0-0:module:module``, and for it the name is the only
    evidence. Two sources, both from symbols the analysis already holds:

    - module names: the stem of every analyzed ``.rs`` file (``src/util.rs``
      -> ``util``) and the directory of every ``mod.rs`` (``src/net/mod.rs``
      -> ``net``), which a 2018-edition ``use util::helper`` beside
      ``mod util;`` names;
    - the crate's own published name: every Cargo.toml ``[package]`` name,
      hyphens folded (``my-crate`` -> ``my_crate``), which a ``tests/`` or
      ``src/bin/`` file imports the library by.

    Over-matching only lowers a diagnostic count; a crate that really depends
    on a crate sharing a local module's name cannot spell that import with a
    bare root anyway (rustc rejects the ambiguity unless it is written
    ``::name``, which yields no root here).
    """
    roots: set[str] = set()
    for s in ctx.symbols:
        if s.language == "rust" and s.kind == "file" and s.path.endswith(".rs"):
            parts = s.path[:-3].split("/")
            if parts[-1] == "mod" and len(parts) > 1:
                roots.add(parts[-2])
            elif parts[-1] not in _RUST_NON_MODULE_STEMS:
                roots.add(parts[-1])
        elif (s.language == "toml" and s.kind == "package"
              and s.path.rsplit("/", 1)[-1] == "Cargo.toml"):
            roots.add(_normalize_crate_name(s.name))
    return roots


def _count_import_edges(ctx: LinkerContext) -> int:
    """Count the third-party import edges this linker could link to a manifest.

    Only Rust and Python imports are read by :func:`link_dependencies`
    (``_extract_root_package`` returns None for every other language), and a
    toolchain/stdlib import (``std::``, ``json``) is declared in no manifest.
    Counting every ``imports`` edge made the partial-requirement warning fire
    on any repo with imports and no TOML -- e.g. "found 9740 Import edges ...
    but 0 TOML dependency declarations" on a Phoenix app whose imports are
    Elixir and JavaScript, whose mix.exs / package.json this linker never
    reads (WI-juzaj). The stdlib test is the single-source python catalog
    (ADR-0041 §3).

    First-party imports are not counted either: no manifest declares the repo's
    own code. An edge whose dst is an in-repo symbol id is first-party by the
    ADR-0037 definition of resolution -- the same ``dst in symbol ids`` test the
    finalize boundary step uses, read directly because ``Edge.is_resolved`` is
    still the producer's advisory default (True) when linkers run. That is how
    the Python analyzer reports ``from pkg import b``; counting it made a repo
    whose modules import each other warn about missing pyproject dependencies
    with no third-party import at all (INV-nuraf). A Rust import that did not
    resolve gets the by-name first-party test (:func:`_rust_first_party_roots`).
    """
    from ..io_boundary import load_catalog

    python_catalog = load_catalog("python")
    in_repo_ids = {s.id for s in ctx.symbols}
    rust_first_party: set[str] | None = None
    count = 0
    for e in ctx.edges:
        if e.edge_type != "imports" or e.dst in in_repo_ids:
            continue
        root = _extract_root_package(e.dst)
        if not root:
            continue
        if e.dst.startswith("rust:"):
            if root in _RUST_NON_DEPENDENCY_ROOTS:
                continue
            if rust_first_party is None:
                rust_first_party = _rust_first_party_roots(ctx)
            if root not in rust_first_party:
                count += 1
        elif not python_catalog.is_stdlib_module(root):
            count += 1
    return count


DEPENDENCY_REQUIREMENTS = [
    LinkerRequirement(
        name="toml_dependencies",
        description="TOML dependency declarations (Cargo.toml, pyproject.toml)",
        check=_count_toml_dependencies,
        languages=("rust", "python"),
    ),
    LinkerRequirement(
        name="import_edges",
        # User-visible in the warning text; see _count_import_edges for what
        # is excluded (stdlib/toolchain and first-party imports).
        description="third-party Rust/Python import edges",
        check=_count_import_edges,
        languages=("rust", "python"),
    ),
]


@register_linker(
    "dependency-linker",
    priority=80,  # Run late, after all imports have been collected
    description="Dependency linking (imports to manifest declarations)",
    requirements=DEPENDENCY_REQUIREMENTS,
    # CNF: the code reads TOML ``kind="dependency"`` symbols (Cargo.toml,
    # pyproject.toml) and ``imports`` edges whose dst starts with ``rust:`` or
    # ``python:`` — ``_extract_root_package`` skips every other language. The
    # OR-clause below is broader than what the code consumes and omits
    # ``toml``.
    depends_on=[["python", "javascript", "ruby", "java", "go", "rust", "csharp", "kotlin", "scala", "elixir", "php", "swift", "dart"]],
    activation=always_on_unreviewed(),
)
def dependency_linker(ctx: LinkerContext) -> LinkerResult:
    """Dependency linker for registry-based dispatch.

    This wraps link_dependencies() to use the LinkerContext/LinkerResult interface.
    Extracts TOML symbols and edges from ctx and delegates to core linking.
    """
    toml_symbols = _get_toml_symbols(ctx)
    result = link_dependencies(
        toml_symbols=toml_symbols,
        code_edges=ctx.edges,
        code_symbols=ctx.symbols,
    )

    return LinkerResult(
        symbols=[],  # dependency linker doesn't create symbols
        edges=result.edges,
        run=result.run,
    )
