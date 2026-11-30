# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for dependency linker.

Tests that the linker correctly connects:
- Cargo.toml dependencies to Rust `use` imports
- pyproject.toml dependencies to Python imports
"""

from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers.dependency import (
    PASS_ID,
    DependencyLinkResult,
    link_dependencies,
)


def test_pass_id():
    """Verify pass ID is set correctly."""
    assert PASS_ID == "dependency-linker"


def test_link_rust_dependencies():
    """Test linking Rust imports to Cargo.toml dependencies."""
    # Create a Cargo.toml dependency symbol
    cargo_dep = Symbol(
        id="toml:sha256:abc123",
        stable_id=None,
        shape_id=None,
        qualified_name="serde",
        fingerprint="fp1",
        kind="dependency",
        name="serde",
        path="Cargo.toml",
        language="toml",
        span=Span(start_line=5, start_col=0, end_line=5, end_col=15),
        origin="toml",
    )

    # Create a Rust file ID symbol
    rust_file = Symbol(
        id="rust:sha256:file1",
        stable_id=None,
        shape_id=None,
        qualified_name="src/main.rs",
        fingerprint="fp2",
        kind="file",
        name="src/main.rs",
        path="src/main.rs",
        language="rust",
        span=Span(start_line=1, start_col=0, end_line=100, end_col=0),
        origin="rust",
    )

    # Create an import edge from the Rust file to serde
    import_edge = Edge(
        id="edge:sha256:imp1",
        src="rust:sha256:file1",
        dst="rust:serde::Serialize:0-0:module:module",
        edge_type="imports",
        line=3,
        confidence=0.95,
        origin="rust",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[cargo_dep],
        code_edges=[import_edge],
        code_symbols=[rust_file],
    )

    assert isinstance(result, DependencyLinkResult)
    assert len(result.edges) >= 1

    dep_edge = result.edges[0]
    assert dep_edge.edge_type == "depends_on_manifest"
    assert dep_edge.src == "rust:sha256:file1"  # The importing file
    assert dep_edge.dst == "toml:sha256:abc123"  # The dependency declaration


def test_link_python_dependencies():
    """Test linking Python imports to pyproject.toml dependencies."""
    # Create a pyproject.toml dependency symbol
    pyproject_dep = Symbol(
        id="toml:sha256:pyreq1",
        stable_id=None,
        shape_id=None,
        qualified_name="requests",
        fingerprint="fp1",
        kind="dependency",
        name="requests",
        path="pyproject.toml",
        language="toml",
        span=Span(start_line=10, start_col=0, end_line=10, end_col=20),
        origin="toml",
    )

    # Create a Python file ID symbol
    python_file = Symbol(
        id="python:sha256:file1",
        stable_id=None,
        shape_id=None,
        qualified_name="src/app.py",
        fingerprint="fp2",
        kind="module",
        name="src/app.py",
        path="src/app.py",
        language="python",
        span=Span(start_line=1, start_col=0, end_line=50, end_col=0),
        origin="python",
    )

    # Create an import edge from the Python file to requests
    import_edge = Edge(
        id="edge:sha256:imp1",
        src="python:sha256:file1",
        dst="python:requests:0-0:module:module",
        edge_type="imports",
        line=2,
        confidence=0.95,
        origin="python",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[pyproject_dep],
        code_edges=[import_edge],
        code_symbols=[python_file],
    )

    assert len(result.edges) >= 1

    dep_edge = result.edges[0]
    assert dep_edge.edge_type == "depends_on_manifest"
    assert "requests" in pyproject_dep.name


def test_no_match_different_dependencies():
    """Test that unrelated imports and dependencies don't link."""
    cargo_dep = Symbol(
        id="toml:sha256:abc123",
        stable_id=None,
        shape_id=None,
        qualified_name="serde",
        fingerprint="fp1",
        kind="dependency",
        name="serde",
        path="Cargo.toml",
        language="toml",
        span=Span(start_line=5, start_col=0, end_line=5, end_col=15),
        origin="toml",
    )

    # Import a completely different crate
    import_edge = Edge(
        id="edge:sha256:imp1",
        src="rust:sha256:file1",
        dst="rust:tokio::sync:0-0:module:module",
        edge_type="imports",
        line=3,
        confidence=0.95,
        origin="rust",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[cargo_dep],
        code_edges=[import_edge],
        code_symbols=[],
    )

    assert len(result.edges) == 0


def _dep_sym(sym_id: str, name: str, manifest_path: str) -> Symbol:
    return Symbol(
        id=sym_id, stable_id=None, shape_id=None, qualified_name=name,
        fingerprint=sym_id, kind="dependency", name=name, path=manifest_path,
        language="toml",
        span=Span(start_line=1, start_col=0, end_line=1, end_col=10),
        origin="toml",
    )


def _file_sym(sym_id: str, file_path: str) -> Symbol:
    return Symbol(
        id=sym_id, stable_id=None, shape_id=None, qualified_name=file_path,
        fingerprint=sym_id, kind="file", name=file_path, path=file_path,
        language="python",
        span=Span(start_line=1, start_col=0, end_line=1, end_col=0),
        origin="python",
    )


def _import_edge(edge_id: str, src_id: str, dep_name: str) -> Edge:
    return Edge(
        id=edge_id, src=src_id,
        dst=f"python:{dep_name}:0-0:module:module",
        edge_type="imports", line=1, confidence=0.95,
        origin="python", origin_run_id="test",
    )


def test_depends_on_manifest_attributes_to_nearest_package_manifest():
    """WI-timon: when the same dependency name is declared in MULTIPLE monorepo
    manifests, a file's depends_on_manifest edge must point to its OWN package's
    manifest (nearest enclosing directory), not whichever manifest happened to be
    processed last into a global flat lookup."""
    dep_a = _dep_sym("toml:a:rich", "rich", "packages/a/pyproject.toml")
    dep_b = _dep_sym("toml:b:rich", "rich", "packages/b/pyproject.toml")
    file_a = _file_sym("python:a-mod", "packages/a/src/a/mod.py")
    edge = _import_edge("e1", "python:a-mod", "rich")

    result = link_dependencies(
        toml_symbols=[dep_a, dep_b], code_edges=[edge], code_symbols=[file_a]
    )
    dep_edges = [e for e in result.edges if e.edge_type == "depends_on_manifest"]
    assert len(dep_edges) == 1, dep_edges
    # Must attribute to package A's manifest, NOT dep_b (the last-processed).
    assert dep_edges[0].dst == "toml:a:rich", dep_edges[0].dst


def test_depends_on_manifest_single_manifest_unchanged():
    """A dependency declared in only ONE manifest links to it regardless of the
    importing file's location (no regression for non-monorepo repos)."""
    dep = _dep_sym("toml:root:rich", "rich", "pyproject.toml")
    file_s = _file_sym("python:mod", "src/app.py")
    edge = _import_edge("e1", "python:mod", "rich")

    result = link_dependencies(
        toml_symbols=[dep], code_edges=[edge], code_symbols=[file_s]
    )
    dep_edges = [e for e in result.edges if e.edge_type == "depends_on_manifest"]
    assert len(dep_edges) == 1
    assert dep_edges[0].dst == "toml:root:rich"


def test_depends_on_manifest_root_manifest_is_nearest_when_file_at_root():
    """A file NOT under any nested package dir attributes to a shared/root
    manifest (the shallowest enclosing dir) when the dep is multiply-declared."""
    dep_root = _dep_sym("toml:root:rich", "rich", "pyproject.toml")
    dep_pkg = _dep_sym("toml:pkg:rich", "rich", "packages/a/pyproject.toml")
    file_root = _file_sym("python:root-mod", "tools/script.py")
    edge = _import_edge("e1", "python:root-mod", "rich")

    result = link_dependencies(
        toml_symbols=[dep_pkg, dep_root], code_edges=[edge],
        code_symbols=[file_root],
    )
    dep_edges = [e for e in result.edges if e.edge_type == "depends_on_manifest"]
    assert len(dep_edges) == 1
    # tools/script.py is under the root manifest's dir ("") but not packages/a.
    assert dep_edges[0].dst == "toml:root:rich", dep_edges[0].dst


def test_depends_on_manifest_ambiguous_fallback_is_deterministic():
    """When the importing file is not resolvable to a path (src not in
    code_symbols) and the dep is multiply-declared, fall back deterministically
    (first-by-id) and flag the uncertainty — not last-writer-wins."""
    dep_b = _dep_sym("toml:b:rich", "rich", "packages/b/pyproject.toml")
    dep_a = _dep_sym("toml:a:rich", "rich", "packages/a/pyproject.toml")
    edge = _import_edge("e1", "python:unknown-file", "rich")

    result = link_dependencies(
        toml_symbols=[dep_b, dep_a], code_edges=[edge], code_symbols=[]
    )
    dep_edges = [e for e in result.edges if e.edge_type == "depends_on_manifest"]
    assert len(dep_edges) == 1
    # Deterministic: sorted-by-id first is toml:a:rich regardless of input order.
    assert dep_edges[0].dst == "toml:a:rich", dep_edges[0].dst
    # Ambiguous attribution carries the registered disambiguation_fallback flag
    # and the INV-zuhub contract (confidence <= 0.5), not a confident 0.9.
    assert dep_edges[0].meta.get("disambiguation_fallback") is True
    assert dep_edges[0].confidence <= 0.5


def test_depends_on_manifest_file_outside_all_package_dirs_falls_back():
    """An importer whose path is under NO candidate manifest dir (and there is no
    root manifest) falls back deterministically with the ambiguity flag — the
    importing_path-set-but-no-enclosure branch."""
    dep_a = _dep_sym("toml:a:rich", "rich", "packages/a/pyproject.toml")
    dep_b = _dep_sym("toml:b:rich", "rich", "packages/b/pyproject.toml")
    file_out = _file_sym("python:out", "scripts/tool.py")
    edge = _import_edge("e1", "python:out", "rich")

    result = link_dependencies(
        toml_symbols=[dep_a, dep_b], code_edges=[edge], code_symbols=[file_out]
    )
    dep_edges = [e for e in result.edges if e.edge_type == "depends_on_manifest"]
    assert len(dep_edges) == 1
    assert dep_edges[0].dst == "toml:a:rich"
    assert dep_edges[0].meta.get("disambiguation_fallback") is True


def _scoped_dep_sym(sym_id: str, name: str, manifest_path: str, scope: str) -> Symbol:
    sym = _dep_sym(sym_id, name, manifest_path)
    sym.meta = {"dependency_scope": scope}
    return sym


def _one_manifest_declarations() -> list[Symbol]:
    """``requests`` declared four times in one pyproject, as its tables allow."""
    return [
        _scoped_dep_sym("toml:root:2:requests", "requests", "pyproject.toml", "build"),
        _scoped_dep_sym("toml:root:6:requests", "requests", "pyproject.toml", "dev"),
        _dep_sym("toml:root:13:requests", "requests", "pyproject.toml"),
        _scoped_dep_sym("toml:root:21:requests", "requests", "pyproject.toml", "optional"),
    ]


def _linked(toml_symbols: list[Symbol], code_symbols: list[Symbol]) -> Edge:
    edge = _import_edge("e1", "python:mod", "requests")
    result = link_dependencies(
        toml_symbols=toml_symbols, code_edges=[edge], code_symbols=code_symbols,
    )
    dep_edges = [e for e in result.edges if e.edge_type == "depends_on_manifest"]
    assert len(dep_edges) == 1, dep_edges
    return dep_edges[0]


def test_one_manifest_links_to_its_runtime_declaration_in_any_order():
    """A package a manifest declares in several tables (runtime, an extra, a
    dev group, the build requirements) links to the runtime declaration,
    wherever the tables stand in the file."""
    import itertools

    file_s = _file_sym("python:mod", "src/app.py")
    for order in itertools.permutations(_one_manifest_declarations()):
        edge = _linked(list(order), [file_s])
        assert edge.dst == "toml:root:13:requests", [s.id for s in order]
        assert edge.confidence == 0.9
        assert edge.meta is None


def test_one_manifest_is_not_an_ambiguous_fallback():
    """Several declarations in ONE manifest are not several manifests: an
    importer with no known path still gets the confident edge it got when the
    manifest had one declaration."""
    edge = _linked(_one_manifest_declarations(), [])
    assert edge.dst == "toml:root:13:requests"
    assert edge.confidence == 0.9
    assert edge.meta is None


def test_scoped_declarations_rank_optional_then_dev_then_build():
    """With no runtime declaration the nearest role to runtime is taken; a
    scope outside the vocabulary ranks last."""
    file_s = _file_sym("python:mod", "src/app.py")
    odd = _scoped_dep_sym("toml:root:1:requests", "requests", "pyproject.toml", "odd")
    build, dev, _runtime, optional = _one_manifest_declarations()
    assert _linked([odd, build, dev, optional], [file_s]).dst == optional.id
    assert _linked([odd, build, dev], [file_s]).dst == dev.id
    assert _linked([odd, build], [file_s]).dst == build.id
    assert _linked([odd], [file_s]).dst == odd.id


def test_nearest_manifest_wins_over_the_role_of_the_declaration():
    """The role only chooses among the declarations of one manifest."""
    root_runtime = _dep_sym("toml:root:requests", "requests", "pyproject.toml")
    pkg_dev = _scoped_dep_sym(
        "toml:a:requests", "requests", "packages/a/pyproject.toml", "dev")
    file_a = _file_sym("python:mod", "packages/a/tests/test_x.py")
    assert _linked([root_runtime, pkg_dev], [file_a]).dst == "toml:a:requests"


def test_multiple_files_import_same_dependency():
    """Test that multiple files importing same dep each get an edge."""
    cargo_dep = Symbol(
        id="toml:sha256:abc123",
        stable_id=None,
        shape_id=None,
        qualified_name="serde",
        fingerprint="fp1",
        kind="dependency",
        name="serde",
        path="Cargo.toml",
        language="toml",
        span=Span(start_line=5, start_col=0, end_line=5, end_col=15),
        origin="toml",
    )

    import_edge1 = Edge(
        id="edge:sha256:imp1",
        src="rust:sha256:file1",
        dst="rust:serde::Serialize:0-0:module:module",
        edge_type="imports",
        line=3,
        confidence=0.95,
        origin="rust",

        origin_run_id="test",
    )

    import_edge2 = Edge(
        id="edge:sha256:imp2",
        src="rust:sha256:file2",
        dst="rust:serde::Deserialize:0-0:module:module",
        edge_type="imports",
        line=5,
        confidence=0.95,
        origin="rust",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[cargo_dep],
        code_edges=[import_edge1, import_edge2],
        code_symbols=[],
    )

    assert len(result.edges) == 2
    sources = {e.src for e in result.edges}
    assert "rust:sha256:file1" in sources
    assert "rust:sha256:file2" in sources


def test_empty_inputs():
    """Test with empty inputs."""
    result = link_dependencies(
        toml_symbols=[],
        code_edges=[],
        code_symbols=[],
    )

    assert isinstance(result, DependencyLinkResult)
    assert len(result.edges) == 0
    assert result.run is not None


def test_run_metadata():
    """Test that run metadata is populated."""
    cargo_dep = Symbol(
        id="toml:sha256:abc123",
        stable_id=None,
        shape_id=None,
        qualified_name="serde",
        fingerprint="fp1",
        kind="dependency",
        name="serde",
        path="Cargo.toml",
        language="toml",
        span=Span(start_line=5, start_col=0, end_line=5, end_col=15),
        origin="toml",
    )

    import_edge = Edge(
        id="edge:sha256:imp1",
        src="rust:sha256:file1",
        dst="rust:serde::Serialize:0-0:module:module",
        edge_type="imports",
        line=3,
        confidence=0.95,
        origin="rust",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[cargo_dep],
        code_edges=[import_edge],
        code_symbols=[],
    )

    assert result.run is not None
    assert result.run.pass_id == PASS_ID
    assert result.run.duration_ms >= 0


def test_rust_underscore_crate_name():
    """Test that crate names with underscores/hyphens are matched."""
    # In Cargo.toml, it's `my-crate`, but in Rust code it's `my_crate`
    cargo_dep = Symbol(
        id="toml:sha256:abc123",
        stable_id=None,
        shape_id=None,
        qualified_name="my-crate",
        fingerprint="fp1",
        kind="dependency",
        name="my-crate",
        path="Cargo.toml",
        language="toml",
        span=Span(start_line=5, start_col=0, end_line=5, end_col=15),
        origin="toml",
    )

    import_edge = Edge(
        id="edge:sha256:imp1",
        src="rust:sha256:file1",
        dst="rust:my_crate::Something:0-0:module:module",
        edge_type="imports",
        line=3,
        confidence=0.95,
        origin="rust",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[cargo_dep],
        code_edges=[import_edge],
        code_symbols=[],
    )

    assert len(result.edges) == 1


def test_python_submodule_import():
    """Test that importing a submodule links to the parent package."""
    pyproject_dep = Symbol(
        id="toml:sha256:pyreq1",
        stable_id=None,
        shape_id=None,
        qualified_name="requests",
        fingerprint="fp1",
        kind="dependency",
        name="requests",
        path="pyproject.toml",
        language="toml",
        span=Span(start_line=10, start_col=0, end_line=10, end_col=20),
        origin="toml",
    )

    # Import requests.adapters (submodule)
    import_edge = Edge(
        id="edge:sha256:imp1",
        src="python:sha256:file1",
        dst="python:requests.adapters:0-0:module:module",
        edge_type="imports",
        line=2,
        confidence=0.95,
        origin="python",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[pyproject_dep],
        code_edges=[import_edge],
        code_symbols=[],
    )

    assert len(result.edges) == 1


def _pyproject_dep(name: str, line: int) -> Symbol:
    return Symbol(
        id=f"toml:pyproject.toml:{line}-{line}:{name}:dependency",
        stable_id=None, shape_id=None, qualified_name=None, fingerprint=None,
        kind="dependency", name=name, path="pyproject.toml", language="toml",
        span=Span(start_line=line, start_col=0, end_line=line, end_col=20),
        origin="toml",
    )


def _py_import(module: str, i: int) -> Edge:
    return Edge(
        id=f"edge:sha256:imp{i}", src=f"python:m{i}.py:1-1:file:file",
        dst=f"python:{module}:0-0:module:module", edge_type="imports",
        line=1, confidence=0.95, origin="python", origin_run_id="test",
    )


def test_python_dotted_distribution_name():
    """A dependency whose distribution name is dotted (``ruamel.yaml``,
    ``zope.interface``: a namespace package's distribution) is the import of
    that dotted module, not of its head (WI-nitud). The longest declared
    dotted prefix of the imported module wins; an undotted name still matches
    the import's root."""
    deps = [_pyproject_dep("ruamel.yaml", 3), _pyproject_dep("zope.interface", 4),
            _pyproject_dep("zope", 5), _pyproject_dep("requests", 6)]
    imports = [_py_import("ruamel.yaml", 1), _py_import("ruamel.yaml.comments", 2),
               _py_import("zope.interface.verify", 3), _py_import("zope.event", 4),
               _py_import("requests.adapters", 5), _py_import("ruamel", 6)]
    result = link_dependencies(toml_symbols=deps, code_edges=imports, code_symbols=[])
    got = {(e.src, e.dst.split(":")[3]) for e in result.edges}
    nested = link_dependencies(
        toml_symbols=[_pyproject_dep("ns.pkg", 7), _pyproject_dep("ns.pkg.sub", 8)],
        code_edges=[_py_import("ns.pkg.sub.mod", 7)], code_symbols=[],
    )
    assert [e.dst.split(":")[3] for e in nested.edges] == ["ns.pkg.sub"]
    assert got == {
        ("python:m1.py:1-1:file:file", "ruamel.yaml"),
        ("python:m2.py:1-1:file:file", "ruamel.yaml"),
        ("python:m3.py:1-1:file:file", "zope.interface"),
        ("python:m4.py:1-1:file:file", "zope"),
        ("python:m5.py:1-1:file:file", "requests"),
    }


def test_ignores_non_import_edges():
    """Test that non-import edges are ignored."""
    cargo_dep = Symbol(
        id="toml:sha256:abc123",
        stable_id=None,
        shape_id=None,
        qualified_name="serde",
        fingerprint="fp1",
        kind="dependency",
        name="serde",
        path="Cargo.toml",
        language="toml",
        span=Span(start_line=5, start_col=0, end_line=5, end_col=15),
        origin="toml",
    )

    # A calls edge, not an imports edge
    calls_edge = Edge(
        id="edge:sha256:call1",
        src="rust:sha256:file1",
        dst="rust:serde::to_string:0-0:function:function",
        edge_type="calls",
        line=10,
        confidence=0.9,
        origin="rust",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[cargo_dep],
        code_edges=[calls_edge],
        code_symbols=[],
    )

    assert len(result.edges) == 0


def test_ignores_non_dependency_toml_symbols():
    """Test that non-dependency TOML symbols are ignored."""
    # A table symbol, not a dependency
    table_sym = Symbol(
        id="toml:sha256:tbl1",
        stable_id=None,
        shape_id=None,
        qualified_name="package",
        fingerprint="fp1",
        kind="table",
        name="package",
        path="Cargo.toml",
        language="toml",
        span=Span(start_line=1, start_col=0, end_line=1, end_col=10),
        origin="toml",
    )

    import_edge = Edge(
        id="edge:sha256:imp1",
        src="rust:sha256:file1",
        dst="rust:serde::Serialize:0-0:module:module",
        edge_type="imports",
        line=3,
        confidence=0.95,
        origin="rust",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[table_sym],
        code_edges=[import_edge],
        code_symbols=[],
    )

    assert len(result.edges) == 0


def test_ignores_unsupported_language_imports():
    """Test that imports from unsupported languages are skipped."""
    cargo_dep = Symbol(
        id="toml:sha256:abc123",
        stable_id=None,
        shape_id=None,
        qualified_name="serde",
        fingerprint="fp1",
        kind="dependency",
        name="serde",
        path="Cargo.toml",
        language="toml",
        span=Span(start_line=5, start_col=0, end_line=5, end_col=15),
        origin="toml",
    )

    # A Go import (not Rust or Python)
    import_edge = Edge(
        id="edge:sha256:imp1",
        src="go:sha256:file1",
        dst="go:github.com/user/pkg:0-0:module:module",
        edge_type="imports",
        line=3,
        confidence=0.95,
        origin="go",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[cargo_dep],
        code_edges=[import_edge],
        code_symbols=[],
    )

    assert len(result.edges) == 0


def test_deduplicates_same_file_same_dependency():
    """Test that same file importing same dep multiple times gets one edge."""
    cargo_dep = Symbol(
        id="toml:sha256:abc123",
        stable_id=None,
        shape_id=None,
        qualified_name="serde",
        fingerprint="fp1",
        kind="dependency",
        name="serde",
        path="Cargo.toml",
        language="toml",
        span=Span(start_line=5, start_col=0, end_line=5, end_col=15),
        origin="toml",
    )

    # Same file imports serde twice
    import_edge1 = Edge(
        id="edge:sha256:imp1",
        src="rust:sha256:file1",
        dst="rust:serde::Serialize:0-0:module:module",
        edge_type="imports",
        line=3,
        confidence=0.95,
        origin="rust",

        origin_run_id="test",
    )

    import_edge2 = Edge(
        id="edge:sha256:imp2",
        src="rust:sha256:file1",  # Same source file
        dst="rust:serde::Deserialize:0-0:module:module",
        edge_type="imports",
        line=4,
        confidence=0.95,
        origin="rust",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[cargo_dep],
        code_edges=[import_edge1, import_edge2],
        code_symbols=[],
    )

    # Should only produce one edge (deduplicated)
    assert len(result.edges) == 1


def test_rust_import_no_namespace():
    """Test Rust imports with no :: separator."""
    cargo_dep = Symbol(
        id="toml:sha256:abc123",
        stable_id=None,
        shape_id=None,
        qualified_name="log",
        fingerprint="fp1",
        kind="dependency",
        name="log",
        path="Cargo.toml",
        language="toml",
        span=Span(start_line=5, start_col=0, end_line=5, end_col=15),
        origin="toml",
    )

    # Import like `use log;` without ::
    import_edge = Edge(
        id="edge:sha256:imp1",
        src="rust:sha256:file1",
        dst="rust:log:0-0:module:module",
        edge_type="imports",
        line=3,
        confidence=0.95,
        origin="rust",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[cargo_dep],
        code_edges=[import_edge],
        code_symbols=[],
    )

    assert len(result.edges) == 1


def test_python_simple_import():
    """Test Python import without dots or colons."""
    pyproject_dep = Symbol(
        id="toml:sha256:pyreq1",
        stable_id=None,
        shape_id=None,
        qualified_name="flask",
        fingerprint="fp1",
        kind="dependency",
        name="flask",
        path="pyproject.toml",
        language="toml",
        span=Span(start_line=10, start_col=0, end_line=10, end_col=20),
        origin="toml",
    )

    # Simple import like `import flask`
    import_edge = Edge(
        id="edge:sha256:imp1",
        src="python:sha256:file1",
        dst="python:flask",
        edge_type="imports",
        line=2,
        confidence=0.95,
        origin="python",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[pyproject_dep],
        code_edges=[import_edge],
        code_symbols=[],
    )

    assert len(result.edges) == 1


def test_rust_bare_crate_import():
    """Test Rust import with just the crate name, no separators."""
    cargo_dep = Symbol(
        id="toml:sha256:abc123",
        stable_id=None,
        shape_id=None,
        qualified_name="log",
        fingerprint="fp1",
        kind="dependency",
        name="log",
        path="Cargo.toml",
        language="toml",
        span=Span(start_line=5, start_col=0, end_line=5, end_col=15),
        origin="toml",
    )

    # Bare crate import: just "rust:log" with no :: or :
    import_edge = Edge(
        id="edge:sha256:imp1",
        src="rust:sha256:file1",
        dst="rust:log",
        edge_type="imports",
        line=3,
        confidence=0.95,
        origin="rust",

        origin_run_id="test",
    )

    result = link_dependencies(
        toml_symbols=[cargo_dep],
        code_edges=[import_edge],
        code_symbols=[],
    )

    assert len(result.edges) == 1


def _bare_import(dst: str) -> Edge:
    return Edge.create(src="f", dst=dst, edge_type="imports", line=1,
                       origin="test", origin_run_id="test")


def test_import_requirement_counts_only_linkable_imports(tmp_path):
    """WI-juzaj: the import_edges requirement counts only the third-party
    Rust/Python imports link_dependencies can use, so a repo whose imports are
    Elixir/JS (or stdlib-only Python) does not trigger a partial-requirement
    warning about Cargo.toml/pyproject.toml."""
    from hypergumbo_core.linkers.dependency import _count_import_edges
    from hypergumbo_core.linkers.registry import LinkerContext

    edges = [
        _bare_import("elixir:Phoenix.LiveView:0-0:module:module"),
        _bare_import("javascript:leaflet:0-0:module:module"),
        _bare_import("python:json:0-0:module:module"),
        _bare_import("python:os.path:0-0:module:module"),
        _bare_import("rust:std::collections::HashMap:0-0:module:module"),
        _bare_import("rust:crate::util:0-0:module:module"),
        _bare_import("python:requests.adapters:0-0:module:module"),
        _bare_import("rust:serde::Serialize:0-0:module:module"),
        Edge.create(src="f", dst="python:click:0-0:x:unresolved", edge_type="calls",
                    line=1, origin="test", origin_run_id="test"),
    ]
    ctx = LinkerContext(repo_root=tmp_path, edges=edges)
    assert _count_import_edges(ctx) == 2


def test_import_requirement_description_names_languages():
    from hypergumbo_core.linkers.dependency import DEPENDENCY_REQUIREMENTS

    by_name = {r.name: r.description for r in DEPENDENCY_REQUIREMENTS}
    assert by_name["import_edges"] == "third-party Rust/Python import edges"
    assert "Cargo.toml" in by_name["toml_dependencies"]
    assert "pyproject.toml" in by_name["toml_dependencies"]


def _code_sym(sym_id: str, kind: str, path: str, language: str,
              name: str | None = None) -> Symbol:
    return Symbol(
        id=sym_id, stable_id=None, shape_id=None, qualified_name=name or path,
        fingerprint=sym_id, kind=kind, name=name or path, path=path,
        language=language,
        span=Span(start_line=1, start_col=0, end_line=1, end_col=0),
        origin=language,
    )


def test_import_requirement_skips_resolved_first_party_python_imports(tmp_path):
    """INV-nuraf: an import the analyzer resolved to an in-repo symbol is the
    repo's own code, which no pyproject.toml declares, so it is not counted.
    The dst ids are the exact shapes the Python analyzer emits for
    ``from pkg import b`` / ``import pkg.a`` / ``from pkg.b import fb``."""
    from hypergumbo_core.linkers.dependency import _count_import_edges
    from hypergumbo_core.linkers.registry import LinkerContext

    a_file = "python:src/pkg/a.py:1-1:file:file"
    b_file = "python:src/pkg/b.py:1-1:file:file"
    b_func = "python:src/pkg/b.py:1-2:fb:function"
    symbols = [
        _code_sym(a_file, "file", "src/pkg/a.py", "python"),
        _code_sym(b_file, "file", "src/pkg/b.py", "python"),
        _code_sym(b_func, "function", "src/pkg/b.py", "python", "fb"),
    ]
    edges = [
        Edge.create(src=a_file, dst=b_file, edge_type="imports", line=1,
                    origin="test", origin_run_id="test"),
        Edge.create(src=b_file, dst=a_file, edge_type="imports", line=1,
                    origin="test", origin_run_id="test"),
        Edge.create(src=a_file, dst=b_func, edge_type="imports", line=1,
                    origin="test", origin_run_id="test"),
    ]
    ctx = LinkerContext(repo_root=tmp_path, symbols=symbols, edges=edges)
    assert _count_import_edges(ctx) == 0

    # The third-party control still counts alongside them.
    edges.append(_bare_import("python:requests:0-0:module:module"))
    assert _count_import_edges(ctx) == 1


def test_import_requirement_skips_first_party_rust_modules_and_own_crate(tmp_path):
    """INV-nuraf analogue: Rust import dsts are never resolved to in-repo ids,
    so a crate's own modules (``use util::helper`` beside ``mod util;``,
    ``use net::tcp`` for ``src/net/mod.rs``) and its own crate name (an
    integration test's ``use my_crate::x``) are recognised by name instead."""
    from hypergumbo_core.linkers.dependency import _count_import_edges
    from hypergumbo_core.linkers.registry import LinkerContext

    symbols = [
        _code_sym("rust:src/main.rs:1-1:file:file", "file", "src/main.rs", "rust"),
        _code_sym("rust:src/lib.rs:1-1:file:file", "file", "src/lib.rs", "rust"),
        _code_sym("rust:src/util.rs:1-1:file:file", "file", "src/util.rs", "rust"),
        _code_sym("rust:src/net/mod.rs:1-1:file:file", "file", "src/net/mod.rs",
                  "rust"),
        _code_sym("rust:mod.rs:1-1:file:file", "file", "mod.rs", "rust"),
        _code_sym("toml:Cargo.toml:1-6:my-crate:package", "package", "Cargo.toml",
                  "toml", "my-crate"),
        # A pyproject [project] name is a distribution name, not a Rust crate.
        _code_sym("toml:pyproject.toml:1-5:serde:project", "project",
                  "pyproject.toml", "toml", "serde"),
    ]
    edges = [
        _bare_import("rust:util::helper:0-0:module:module"),
        _bare_import("rust:net::tcp::Stream:0-0:module:module"),
        _bare_import("rust:my_crate::Thing:0-0:module:module"),
        _bare_import("rust:crate::util:0-0:module:module"),
        _bare_import("rust:std::fmt:0-0:module:module"),
        # Still counted. ``main``/``lib``/``mod`` are crate-root
        # and directory-module file names, not module names.
        _bare_import("rust:serde::Serialize:0-0:module:module"),
        _bare_import("rust:main::x:0-0:module:module"),
        _bare_import("rust:mod::x:0-0:module:module"),
    ]
    ctx = LinkerContext(repo_root=tmp_path, symbols=symbols, edges=edges)
    assert _count_import_edges(ctx) == 3


def test_import_requirement_unmet_on_first_party_only_python_repo(tmp_path):
    """INV-nuraf production path: check_linker_requirements (what the
    partial-requirement warning reads) reports 0 third-party imports for a repo
    whose only imports are between its own modules.

    ``repo_root`` is an empty directory: every linker's requirement counters
    run here, and the subprocess-CLI one parses each Python file under the
    root (61 s when the root was the checkout)."""
    from hypergumbo_core.linkers.registry import LinkerContext, check_linker_requirements

    a_file = "python:pkg/a.py:1-1:file:file"
    b_file = "python:pkg/b.py:1-1:file:file"
    ctx = LinkerContext(
        repo_root=tmp_path,
        symbols=[_code_sym(a_file, "file", "pkg/a.py", "python"),
                 _code_sym(b_file, "file", "pkg/b.py", "python")],
        edges=[Edge.create(src=a_file, dst=b_file, edge_type="imports", line=1,
                           origin="test", origin_run_id="test"),
               Edge.create(src=b_file, dst=a_file, edge_type="imports", line=1,
                           origin="test", origin_run_id="test")],
    )
    diag = {d.linker_name: d for d in check_linker_requirements(ctx)}
    reqs = {r.name: r.count for r in diag["dependency-linker"].requirements}
    assert reqs == {"toml_dependencies": 0, "import_edges": 0}
