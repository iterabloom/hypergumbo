# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for VHDL analyzer using tree-sitter-vhdl.

Tests verify that the analyzer correctly extracts:
- Entity declarations
- Architecture definitions
- Package declarations
- Component declarations
- Architecture-entity relationships
"""

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.ir import PASS_VERSION
from hypergumbo_core import __version__
from hypergumbo_lang_extended1.vhdl import (
    PASS_ID,
    analyze_vhdl_files,
    find_vhdl_files,
)


def test_pass_metadata():
    """Verify pass ID and version are set correctly."""
    assert PASS_ID == "vhdl"
    assert PASS_VERSION == __version__


def test_analyze_entity(tmp_path):
    """Test detection of entity declaration."""
    vhdl_file = tmp_path / "counter.vhd"
    vhdl_file.write_text("""
library ieee;
use ieee.std_logic_1164.all;

entity counter is
    port (
        clk   : in  std_logic;
        reset : in  std_logic;
        count : out std_logic_vector(7 downto 0)
    );
end entity counter;
""")
    result = analyze_vhdl_files(tmp_path)

    assert not result.skipped
    entities = [s for s in result.symbols if s.kind == "entity"]
    assert len(entities) >= 1
    assert entities[0].name == "counter"
    assert entities[0].language == "vhdl"


def test_analyze_architecture(tmp_path):
    """Test detection of architecture definition."""
    vhdl_file = tmp_path / "counter.vhd"
    vhdl_file.write_text("""
entity counter is
end entity counter;

architecture rtl of counter is
begin
end architecture rtl;
""")
    result = analyze_vhdl_files(tmp_path)

    architectures = [s for s in result.symbols if s.kind == "architecture"]
    assert len(architectures) >= 1
    assert architectures[0].name == "rtl"

    # Should have implements edge
    impl_edges = [e for e in result.edges if e.edge_type == "implements"]
    assert len(impl_edges) >= 1


def test_analyze_package(tmp_path):
    """Test detection of package declaration."""
    vhdl_file = tmp_path / "my_pkg.vhd"
    vhdl_file.write_text("""
package my_package is
    type state_t is (IDLE, RUNNING, DONE);
end package;
""")
    result = analyze_vhdl_files(tmp_path)

    packages = [s for s in result.symbols if s.kind == "package"]
    assert len(packages) >= 1
    assert packages[0].name == "my_package"


def test_architecture_implements_entity(tmp_path):
    """Test that architecture creates implements edge to entity."""
    vhdl_file = tmp_path / "test.vhd"
    vhdl_file.write_text("""
entity my_entity is
end entity my_entity;

architecture behavioral of my_entity is
begin
end architecture behavioral;
""")
    result = analyze_vhdl_files(tmp_path)

    # Should have implements edge with high confidence
    impl_edges = [e for e in result.edges if e.edge_type == "implements"]
    assert len(impl_edges) >= 1
    assert impl_edges[0].confidence == 0.90  # Internal reference


def test_architecture_with_entity_package_name_collision_prefers_entity(tmp_path):
    """``architecture X of Y`` must bind Y to an entity, not a same-named package.

    WI-morud (sibling to BUG-04 / WI-milak in rust.py): VHDL indexes
    entities, architectures, packages, and components together by
    lowercased name. ``architecture X of Y`` requires Y to be an entity,
    but the dict was kind-blind and last-write-wins, so a project with
    both ``package Foo`` and ``entity Foo`` would mis-resolve the
    architecture's implements edge to whichever was inserted last —
    common in IP-block libraries where the package-of-types and the
    entity-using-those-types share a name.
    """
    pkg_file = tmp_path / "foo_pkg.vhd"
    pkg_file.write_text("""
package foo is
end package foo;
""")
    ent_file = tmp_path / "foo.vhd"
    ent_file.write_text("""
entity foo is
end entity foo;

architecture bar of foo is
begin
end architecture bar;
""")
    result = analyze_vhdl_files(tmp_path)
    assert not result.skipped

    entity_sym = next(
        s for s in result.symbols if s.kind == "entity" and s.name == "foo"
    )
    package_sym = next(
        s for s in result.symbols if s.kind == "package" and s.name == "foo"
    )

    impl_edges = [e for e in result.edges if e.edge_type == "implements"]
    arch_to_entity = [e for e in impl_edges if e.dst == entity_sym.id]
    arch_to_package = [e for e in impl_edges if e.dst == package_sym.id]

    assert arch_to_entity, (
        f"Expected implements edge to entity {entity_sym.id}, "
        f"got edges {[e.dst for e in impl_edges]}"
    )
    assert not arch_to_package, (
        f"Spurious implements edge to package {package_sym.id}: "
        f"{arch_to_package}"
    )
    # Internal-reference confidence preserved.
    assert arch_to_entity[0].confidence == 0.90


def test_architecture_external_entity(tmp_path):
    """Test architecture referencing external entity."""
    vhdl_file = tmp_path / "arch.vhd"
    vhdl_file.write_text("""
architecture rtl of external_entity is
begin
end architecture rtl;
""")
    result = analyze_vhdl_files(tmp_path)

    # Should have implements edge with lower confidence
    impl_edges = [e for e in result.edges if e.edge_type == "implements"]
    assert len(impl_edges) >= 1
    assert impl_edges[0].confidence == 0.70  # External reference


def test_find_vhdl_files(tmp_path):
    """Test that VHDL files are discovered correctly."""
    (tmp_path / "counter.vhd").write_text("entity counter is end;")
    (tmp_path / "alu.vhdl").write_text("entity alu is end;")
    (tmp_path / "not_vhdl.txt").write_text("hello")
    (tmp_path / "subdir").mkdir()
    (tmp_path / "subdir" / "sub.vhd").write_text("entity sub is end;")

    files = list(find_vhdl_files(tmp_path))
    # Should find .vhd and .vhdl files
    assert len(files) >= 3


def test_analyze_empty_directory(tmp_path):
    """Test analysis of directory with no VHDL files."""
    result = analyze_vhdl_files(tmp_path)

    assert not result.skipped
    assert len(result.symbols) == 0
    assert len(result.edges) == 0


def test_analysis_run_metadata(tmp_path):
    """Test that AnalysisRun metadata is correctly set."""
    vhdl_file = tmp_path / "test.vhd"
    vhdl_file.write_text("entity test is end;")

    result = analyze_vhdl_files(tmp_path)

    assert result.run is not None
    assert result.run.pass_id == PASS_ID
    assert result.run.version == PASS_VERSION
    assert result.run.files_analyzed >= 1
    assert result.run.duration_ms >= 0


def test_syntax_error_handling(tmp_path):
    """Test that syntax errors don't crash the analyzer."""
    vhdl_file = tmp_path / "broken.vhd"
    vhdl_file.write_text("entity broken syntax {{{{")

    # Should not raise an exception
    result = analyze_vhdl_files(tmp_path)

    # Result should still be valid
    assert isinstance(result, AnalysisResult)


def test_span_information(tmp_path):
    """Test that span information is correct."""
    vhdl_file = tmp_path / "span.vhd"
    vhdl_file.write_text("""entity test_entity is
end entity;
""")
    result = analyze_vhdl_files(tmp_path)

    entities = [s for s in result.symbols if s.kind == "entity"]
    assert len(entities) >= 1

    # Check span
    assert entities[0].span.start_line >= 1
    assert entities[0].span.end_line >= entities[0].span.start_line


def test_tree_sitter_not_available():
    """Test graceful degradation when tree-sitter is not available."""
    from hypergumbo_lang_extended1.vhdl import is_vhdl_tree_sitter_available

    # The function should return a boolean
    result = is_vhdl_tree_sitter_available()
    assert isinstance(result, bool)


def test_multiple_vhdl_files(tmp_path):
    """Test analysis across multiple VHDL files."""
    (tmp_path / "entity.vhd").write_text("""
entity my_ent is
end entity my_ent;
""")
    (tmp_path / "arch.vhd").write_text("""
architecture rtl of my_ent is
begin
end architecture rtl;
""")

    result = analyze_vhdl_files(tmp_path)

    entities = [s for s in result.symbols if s.kind == "entity"]
    architectures = [s for s in result.symbols if s.kind == "architecture"]
    assert len(entities) >= 1
    assert len(architectures) >= 1


def test_complete_vhdl_example(tmp_path):
    """Test a complete VHDL design structure."""
    vhdl_file = tmp_path / "complete.vhd"
    vhdl_file.write_text("""
library ieee;
use ieee.std_logic_1164.all;

package types_pkg is
    type state_t is (IDLE, RUN, DONE);
end package;

entity fsm is
    port (
        clk   : in  std_logic;
        reset : in  std_logic;
        state : out std_logic_vector(1 downto 0)
    );
end entity fsm;

architecture rtl of fsm is
    signal current_state : state_t;
begin
    process(clk)
    begin
        if rising_edge(clk) then
            if reset = '1' then
                current_state <= IDLE;
            end if;
        end if;
    end process;
end architecture rtl;
""")
    result = analyze_vhdl_files(tmp_path)

    # Check for expected symbol kinds
    kinds = {s.kind for s in result.symbols}
    assert "package" in kinds
    assert "entity" in kinds
    assert "architecture" in kinds

    # Check for implements edge
    impl_edges = [e for e in result.edges if e.edge_type == "implements"]
    assert len(impl_edges) >= 1


# --- Instantiations (WI-vikor part 1) ----------------------------------------
#
# A component or entity instantiation is an ``instantiates`` edge from the
# enclosing architecture to the entity it elaborates. ``work`` is the design's
# own library (IEEE 1076-2008 §13.2) and a library holds one primary unit per
# simple name (§13.1), so an entity name with one holder in the run binds; a
# tie, another library, a configuration, or an entity the run does not declare
# is an unresolved edge.

_CHILD = "entity child is end entity;\narchitecture rtl of child is begin end architecture;\n"


def _write(tmp_path, files: dict[str, str]):
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    return analyze_vhdl_files(tmp_path)


def _inst(result: AnalysisResult) -> list:
    return [e for e in result.edges if e.edge_type == "instantiates"]


def _sym(result: AnalysisResult, kind: str, name: str, path: str | None = None):
    return next(s for s in result.symbols if s.kind == kind and s.name == name
                and (path is None or s.path == path))


def test_entity_instantiation_is_an_instantiates_edge(tmp_path):
    """The item's repro: ``u1 : entity work.child`` in top's architecture."""
    result = _write(tmp_path, {"a.vhd": _CHILD + (
        "entity top is end entity;\narchitecture rtl of top is\nbegin\n"
        "  u1 : entity work.child;\nend architecture;\n")})
    (edge,) = _inst(result)
    top_arch = next(s for s in result.symbols if s.kind == "architecture" and s.path == "a.vhd"
                    and s.span.start_line == 4)
    assert edge.src == top_arch.id
    assert edge.dst == _sym(result, "entity", "child").id
    assert edge.is_resolved
    assert edge.resolved_by == "name"
    assert edge.evidence_type == "ast_new"
    assert edge.line == 6


@pytest.mark.parametrize("form", [
    "u2 : adder port map (a => x);",
    "u3 : component adder port map (a => x);",
    "u4 : entity work.adder(rtl) port map (a => x);",
    "u5 : ENTITY Work.Adder;",
    "u6 : entity adder;",
])
def test_every_instantiation_form_reaches_the_entity(tmp_path, form):
    """A component instantiation binds by the default binding (§7.3.3): the
    entity of the component's name in the work library."""
    result = _write(tmp_path, {
        "adder.vhd": "entity adder is end entity;\narchitecture rtl of adder is begin end;\n",
        "pkg.vhd": "package p is\n  component adder is port (a : in bit); end component;\nend package;\n",
        "top.vhd": ("use work.p.all;\nentity top is end entity;\narchitecture rtl of top is\n"
                    f"  signal x : bit;\nbegin\n  {form}\nend architecture;\n"),
    })
    (edge,) = _inst(result)
    assert edge.src == _sym(result, "architecture", "rtl", "top.vhd").id
    assert edge.dst == _sym(result, "entity", "adder").id


def test_a_label_only_component_instance_is_an_instantiation(tmp_path):
    """``u7 : child;`` parses as a concurrent procedure call; a component of
    that name makes it an instantiation."""
    result = _write(tmp_path, {"a.vhd": _CHILD + (
        "entity top is end entity;\narchitecture rtl of top is\n"
        "  component child is end component;\nbegin\n  u7 : child;\nend architecture;\n")})
    (edge,) = _inst(result)
    assert edge.dst == _sym(result, "entity", "child").id


@pytest.mark.parametrize("statement", ["u : proc_x;", "u : child(1);", "u : p.all;"])
def test_a_labelled_statement_that_names_no_component_is_no_instance(tmp_path, statement):
    """No component of the name, an argument list, a selected name: a call or
    nothing, never an instantiation."""
    result = _write(tmp_path, {"a.vhd": _CHILD + (
        "entity top is end entity;\narchitecture rtl of top is\n"
        f"  component child is end component;\nbegin\n  {statement}\nend architecture;\n")})
    assert _inst(result) == []


def test_an_instantiation_in_a_generate_or_block_comes_from_the_architecture(tmp_path):
    result = _write(tmp_path, {"a.vhd": _CHILD + (
        "entity top is end entity;\narchitecture rtl of top is\nbegin\n"
        "  g : for i in 0 to 1 generate\n    u : entity work.child;\n  end generate;\n"
        "  b : block begin u2 : entity work.child; end block;\nend architecture;\n")})
    top_arch = next(s for s in result.symbols if s.kind == "architecture" and s.span.start_line == 4)
    assert [e.src for e in _inst(result)] == [top_arch.id, top_arch.id]


@pytest.mark.parametrize("decoy", ["a_", "z_"])
def test_two_entities_of_the_name_are_a_tie(tmp_path, decoy):
    """Two holders (two libraries), nothing choosing: unresolved, both file orders."""
    result = _write(tmp_path, {
        "m_child.vhd": _CHILD,
        f"{decoy}other.vhd": _CHILD,
        "top.vhd": "entity top is end;\narchitecture rtl of top is\nbegin\n  u : entity work.child;\nend;\n",
    })
    (edge,) = _inst(result)
    assert not edge.is_resolved
    assert edge.resolved_by is None
    assert edge.meta["callee_name"] == "child"
    assert edge.meta["qualifier"] == "work"


@pytest.mark.parametrize("decoy", ["a_", "z_"])
def test_the_entity_of_the_callers_own_file_wins_a_tie(tmp_path, decoy):
    result = _write(tmp_path, {
        f"{decoy}other.vhd": _CHILD,
        "top.vhd": _CHILD + "entity top is end;\narchitecture rtl of top is\nbegin\n  u : entity work.child;\nend;\n",
    })
    (edge,) = _inst(result)
    assert edge.dst == _sym(result, "entity", "child", "top.vhd").id
    assert edge.resolved_by == "same_file"


@pytest.mark.parametrize("unit, qualifier", [
    ("entity mylib.child", "mylib"),
    ("configuration work.cfg", "work"),
    ("entity work.missing", "work"),
])
def test_what_the_run_cannot_place_is_unresolved(tmp_path, unit, qualifier):
    """Another library's logical name is mapped by tool settings the source does
    not state; a configuration is not a symbol; an entity the run does not
    declare is outside it."""
    result = _write(tmp_path, {"a.vhd": _CHILD + (
        f"entity top is end;\narchitecture rtl of top is\nbegin\n  u : {unit};\nend;\n")})
    (edge,) = _inst(result)
    assert not edge.is_resolved
    assert edge.meta["qualifier"] == qualifier
    assert edge.meta["callee_name"] == unit.split(".")[-1]


def test_a_configuration_specification_rebinds_the_component(tmp_path):
    """``for u1 : child use entity work.other`` names the entity (§7.3.2);
    ``use open`` leaves the instance unbound; a spec with no entity aspect
    keeps the default binding; ``all`` / ``others`` cover the other labels."""
    result = _write(tmp_path, {"a.vhd": _CHILD + (
        "entity other is end;\nentity third is end;\nentity top is end;\n"
        "architecture rtl of top is\n  component child is end component;\n"
        "  for u1 : child use entity work.other(rtl);\n"
        "  for u2 : child use open;\n"
        "  for u3 : child generic map (n => 1);\n"
        "  for u4, u5 : child use configuration work.cfg;\n"
        "  for others : child use entity third;\n"
        "begin\n  u1 : child port map (a => b);\n  u2 : child port map (a => b);\n"
        "  u3 : child port map (a => b);\n  u4 : child port map (a => b);\n"
        "  u6 : child port map (a => b);\nend;\n")})
    by_line = {e.line: e for e in _inst(result)}
    lines = {n: i + 1 for i, n in enumerate(result_lines(tmp_path / "a.vhd"))}
    assert by_line[lines["u1"]].dst == _sym(result, "entity", "other").id
    assert lines["u2"] not in by_line
    assert by_line[lines["u3"]].dst == _sym(result, "entity", "child").id
    assert not by_line[lines["u4"]].is_resolved
    assert by_line[lines["u4"]].meta["callee_name"] == "cfg"
    assert by_line[lines["u6"]].dst == _sym(result, "entity", "third").id


def test_a_configuration_specification_for_all_instances(tmp_path):
    result = _write(tmp_path, {"a.vhd": _CHILD + (
        "entity other is end;\nentity top is end;\narchitecture rtl of top is\n"
        "  component child is end component;\n  for all : child use entity work.other;\n"
        "begin\n  u1 : child port map (a => b);\nend;\n")})
    (edge,) = _inst(result)
    assert edge.dst == _sym(result, "entity", "other").id


def result_lines(path) -> list[str]:
    """The first word of each line of ``path`` (an instance label where there is one)."""
    return [line.split(":")[0].strip() for line in path.read_text().splitlines()]


# --- Functions, procedures and their calls (WI-vikor part 2) ----------------
#
# A subprogram BODY is a ``function`` / ``procedure`` symbol. A call binds to
# what VHDL makes visible at the call (IEEE 1076-2008 §12): a subprogram of a
# region around it (lexical_scope), one of a package of the design's library
# a use clause names (import), or one of the package the call names
# (``p.f`` / ``work.p.f``: qualified). Several, and the argument count not
# choosing: unresolved.

_P = ("package p is\n  function f(x : integer) return integer;\nend package;\n"
      "package body p is\n"
      "  function f(x : integer) return integer is begin return 1; end function;\n"
      "  function g(x : integer) return integer is begin return f(x); end function;\n"
      "  procedure pr(x : integer) is begin null; end procedure;\n"
      "end package body;\n")


def _calls(result: AnalysisResult) -> list:
    return [e for e in result.edges if e.edge_type == "calls"]


def _arch(result: AnalysisResult, path: str):
    return next(s for s in result.symbols if s.kind == "architecture" and s.path == path)


def _top(body: str, *, uses: str = "use work.p.all;\n", decls: str = "") -> str:
    return (f"{uses}entity top is end;\narchitecture rtl of top is\n{decls}"
            f"  signal s : integer;\nbegin\n{body}end;\n")


def test_subprogram_bodies_are_symbols(tmp_path):
    """The item's repro (``function f`` in top's architecture), a package
    body's subprograms, nested ones; a specification without a body and an
    operator are no symbol."""
    result = _write(tmp_path, {"p.vhd": _P + (
        "package body q is\n  function \"+\"(a, b : t) return t is begin return a; end function;\n"
        "  procedure outer is\n    function inner return integer is begin return 0; end;\n"
        "  begin null; end procedure;\nend package body;\n"),
        "a.vhd": _CHILD + "entity top is end entity;\narchitecture rtl of top is\n"
                 "  function f(x : integer) return integer is begin return x; end function;\n"
                 "begin\n  u1 : entity work.child;\nend architecture;\n"})
    got = sorted((s.kind, s.name, s.path) for s in result.symbols if s.kind in ("function", "procedure"))
    assert got == [("function", "f", "a.vhd"), ("function", "f", "p.vhd"), ("function", "g", "p.vhd"),
                   ("function", "inner", "p.vhd"), ("procedure", "outer", "p.vhd"),
                   ("procedure", "pr", "p.vhd")]


def test_overloads_have_distinct_stable_ids(tmp_path):
    result = _write(tmp_path, {"p.vhd": (
        "package body p is\n"
        "  function f(x : integer) return integer is begin return 1; end function;\n"
        "  function f(x : bit) return integer is begin return 2; end function;\n"
        "end package body;\n")})
    ids = {s.stable_id for s in result.symbols if s.kind == "function"}
    assert len(ids) == 2


def test_a_call_in_the_package_body_binds_lexically(tmp_path):
    result = _write(tmp_path, {"p.vhd": _P})
    (edge,) = _calls(result)
    assert edge.src == _sym(result, "function", "g").id
    assert edge.dst == _sym(result, "function", "f").id
    assert edge.resolved_by == "lexical_scope"


def test_calls_through_a_use_clause_bind_by_import(tmp_path):
    """``use work.p.all`` in the context clause: a function call in an
    expression, a procedure call statement, in a process and concurrent."""
    result = _write(tmp_path, {"p.vhd": _P, "top.vhd": _top(
        "  s <= f(1);\n  process begin pr(2); wait; end process;\n  pr(3);\n")})
    got = sorted((e.dst, e.resolved_by, e.line) for e in _calls(result) if e.src == _arch(result, "top.vhd").id)
    f, pr = _sym(result, "function", "f").id, _sym(result, "procedure", "pr").id
    assert got == sorted([(f, "import", 6), (pr, "import", 7), (pr, "import", 8)])


def test_an_architecture_sees_its_entitys_use_clauses(tmp_path):
    """A secondary unit sees its primary unit's context clause (§13.4), in
    another file too."""
    result = _write(tmp_path, {
        "p.vhd": _P,
        "e.vhd": "use work.p.all;\nentity top is end;\n",
        "a.vhd": "architecture rtl of top is\n  signal s : integer;\nbegin\n  s <= f(1);\nend;\n",
    })
    (edge,) = [e for e in _calls(result) if e.src == _arch(result, "a.vhd").id]
    assert edge.dst == _sym(result, "function", "f").id
    assert edge.resolved_by == "import"


def test_a_package_made_visible_then_used_by_its_simple_name(tmp_path):
    """``use work.p; use p.all;`` (``use work.all`` alone makes no package's
    items visible)."""
    result = _write(tmp_path, {"p.vhd": _P, "top.vhd": _top(
        "  s <= f(1);\n", uses="use work.all;\nuse work.p;\nuse p.all;\n")})
    (edge,) = [e for e in _calls(result) if e.src == _arch(result, "top.vhd").id]
    assert (edge.dst, edge.resolved_by) == (_sym(result, "function", "f").id, "import")


def test_a_use_clause_in_a_declarative_part_and_one_item(tmp_path):
    """``use work.p.g`` in the architecture makes g visible and f not."""
    result = _write(tmp_path, {"p.vhd": _P, "top.vhd": _top(
        "  s <= g(1) + f(2);\n", uses="", decls="  use work.p.g;\n")})
    got = [(e.dst, e.resolved_by) for e in _calls(result) if e.src == _arch(result, "top.vhd").id]
    assert got == [(_sym(result, "function", "g").id, "import")]


def test_a_call_naming_its_package_is_qualified(tmp_path):
    result = _write(tmp_path, {"p.vhd": _P, "top.vhd": _top(
        "  s <= work.p.f(1) + p.g(2);\n  process begin p.pr(3); wait; end process;\n", uses="")})
    got = sorted((e.dst, e.resolved_by) for e in _calls(result) if e.src == _arch(result, "top.vhd").id)
    assert got == sorted([(_sym(result, "function", "f").id, "qualified"),
                          (_sym(result, "function", "g").id, "qualified"),
                          (_sym(result, "procedure", "pr").id, "qualified")])


@pytest.mark.parametrize("text, qualifier", [
    ("library mylib;\nuse mylib.p.all;\n", None),
    ("library mylib;\nuse mylib.p;\n", "p"),
])
def test_a_package_of_another_library_is_unresolved(tmp_path, text, qualifier):
    """Another library's logical name is mapped by tool settings the source
    does not state: the call stays unresolved, its facts kept."""
    call = "f(1)" if qualifier is None else "p.f(1)"
    result = _write(tmp_path, {"p.vhd": _P, "top.vhd": _top(f"  s <= {call};\n", uses=text)})
    (edge,) = [e for e in _calls(result) if e.src == _arch(result, "top.vhd").id]
    assert not edge.is_resolved
    assert edge.meta["callee_name"] == "f"
    assert edge.meta.get("qualifier") == qualifier
    assert edge.meta["argument_count"] == 1


def test_a_selected_name_that_is_no_package_is_no_call(tmp_path):
    """``r.f(1)`` is a record field or a protected type's method; ``p.c(1)`` a
    constant of the package; ``ieee.x.f(1)`` a library's."""
    result = _write(tmp_path, {"p.vhd": _P, "top.vhd": _top(
        "  s <= r.f(1) + p.c(1) + ieee.x.f(1) + a.b.c.f(1);\n"
        "  process begin obj.pr(1); wait; end process;\n", uses="")})
    assert [e for e in _calls(result) if e.src == _arch(result, "top.vhd").id] == []


def test_an_expression_calls_a_function_and_a_statement_a_procedure(tmp_path):
    """A procedure of the name declared around the call is no candidate for a
    function call in an expression, and the reverse."""
    result = _write(tmp_path, {"p.vhd": _P, "top.vhd": _top(
        "  s <= f(1);\n  process begin g(1); wait; end process;\n",
        decls="  procedure f(x : integer) is begin null; end procedure;\n"
              "  function g(x : integer) return integer is begin return 0; end;\n")})
    got = sorted((e.dst, e.is_resolved) for e in _calls(result) if e.src == _arch(result, "top.vhd").id)
    assert got == [(_sym(result, "function", "f", "p.vhd").id, True)]


@pytest.mark.parametrize("decoy", ["a_", "z_"])
def test_two_used_packages_declaring_the_name_are_a_tie(tmp_path, decoy):
    q = _P.replace("package p", "package q").replace("package body;", "package body q;")
    result = _write(tmp_path, {"m_p.vhd": _P, f"{decoy}q.vhd": q, "top.vhd": _top(
        "  s <= f(1);\n", uses="use work.p.all;\nuse work.q.all;\n")})
    (edge,) = [e for e in _calls(result) if e.src == _arch(result, "top.vhd").id]
    assert not edge.is_resolved
    assert edge.resolved_by is None
    assert edge.meta["argument_count"] == 1


def test_the_argument_count_chooses_among_overloads(tmp_path):
    two = _P.replace("  procedure pr", "  function f(x, y : integer; z : bit := '0') return integer is "
                     "begin return 2; end function;\n  procedure pr")
    result = _write(tmp_path, {"p.vhd": two, "top.vhd": _top("  s <= f(1, 2);\n")})
    (edge,) = [e for e in _calls(result) if e.src == _arch(result, "top.vhd").id]
    assert edge.dst == next(s.id for s in result.symbols if s.name == "f" and s.span.start_line == 7)


def test_a_local_homograph_hides_the_used_one(tmp_path):
    """Same profile: the directly visible declaration hides the potentially
    visible one (§12.4); another profile is an overload, which the argument
    types (not read) choose: unresolved."""
    result = _write(tmp_path, {"p.vhd": _P, "top.vhd": _top(
        "  s <= f(1);\n", decls="  function f(x : integer) return integer is begin return 3; end;\n")})
    (edge,) = [e for e in _calls(result) if e.src == _arch(result, "top.vhd").id]
    assert edge.dst == _sym(result, "function", "f", "top.vhd").id
    assert edge.resolved_by == "lexical_scope"
    other = _write(tmp_path / "x" if (tmp_path / "x").mkdir() is None else tmp_path, {
        "p.vhd": _P, "top.vhd": _top(
            "  s <= f(1);\n", decls="  function f(x : bit) return integer is begin return 3; end;\n")})
    (edge,) = [e for e in _calls(other) if e.src == _arch(other, "top.vhd").id]
    assert not edge.is_resolved


def test_a_name_not_visible(tmp_path):
    """Nothing visible: a procedure call statement is still a call
    (unresolved); in an expression ``f(1)`` may be an array element: no edge."""
    result = _write(tmp_path, {"p.vhd": _P, "top.vhd": _top(
        "  s <= f(1);\n  process begin pr(1); wait; end process;\n", uses="")})
    (edge,) = [e for e in _calls(result) if e.src == _arch(result, "top.vhd").id]
    assert not edge.is_resolved
    assert edge.meta["callee_name"] == "pr"


def test_a_parameterless_function_called_without_parentheses(tmp_path):
    """``h`` alone calls a function that takes no argument; a signal, variable
    or port of the name in the file makes it that object instead."""
    p = _P.replace("  procedure pr", "  function h return integer is begin return 1; end;\n  procedure pr")
    result = _write(tmp_path, {"p.vhd": p, "top.vhd": _top("  s <= h + 1;\n")})
    (edge,) = [e for e in _calls(result) if e.src == _arch(result, "top.vhd").id]
    assert edge.dst == _sym(result, "function", "h").id
    (tmp_path / "x").mkdir()
    shadowed = _write(tmp_path / "x", {"p.vhd": p, "top.vhd": _top("  s <= h + f;\n", decls="  signal h : integer;\n")})
    assert [e for e in _calls(shadowed) if e.src == _arch(shadowed, "top.vhd").id] == []


def test_a_name_the_standard_library_defines_and_the_design_redeclares(tmp_path):
    """The grammar spells ``to_integer`` as a library function; a design's own
    visible ``to_integer`` is the call's target, and with none there is no edge."""
    p = _P.replace("  procedure pr", "  function to_integer(x : bit) return integer is begin return 1; end;\n"
                   "  procedure pr")
    result = _write(tmp_path, {"p.vhd": p, "top.vhd": _top("  s <= to_integer(b) + rising_edge(c);\n")})
    (edge,) = [e for e in _calls(result) if e.src == _arch(result, "top.vhd").id]
    assert edge.dst == _sym(result, "function", "to_integer").id


def test_calls_in_nested_regions(tmp_path):
    """A process's and a subprogram's own subprograms, recursion, and a call
    from a nested subprogram to its parent's sibling."""
    result = _write(tmp_path, {"top.vhd": _top(
        "  process\n    procedure lp is begin null; end procedure;\n  begin\n    lp;\n    wait;\n  end process;\n",
        uses="", decls=("  function fact(n : integer) return integer is\n"
                        "    function one return integer is begin return sib(1); end;\n"
                        "  begin return fact(n - 1) * one; end;\n"
                        "  function sib(n : integer) return integer is begin return n; end;\n"))})
    got = sorted((e.src.split(":")[-2], e.dst.split(":")[-2], e.resolved_by) for e in _calls(result))
    assert got == sorted([("rtl", "lp", "lexical_scope"), ("fact", "fact", "lexical_scope"),
                          ("fact", "one", "lexical_scope"), ("one", "sib", "lexical_scope")])


def test_what_the_visibility_rule_leaves_unread(tmp_path):
    """Pins the two parts of §12 the module docstring says are not read. A
    region's later body is visible to an earlier call in it (§12.2 starts the
    scope at the declaration: VHDL accepts this only when a specification
    declared it first). An inner homograph does not hide the outer one
    (§12.3): the call is a tie, unresolved, never the wrong one."""
    later = _write(tmp_path, {"p.vhd": (
        "package body p is\n"
        "  function a(x : integer) return integer is begin return b(x); end;\n"
        "  function b(x : integer) return integer is begin return x; end;\n"
        "end package body;\n")})
    (edge,) = _calls(later)
    assert (edge.dst, edge.resolved_by) == (_sym(later, "function", "b").id, "lexical_scope")
    (tmp_path / "x").mkdir()
    nested = _write(tmp_path / "x", {"t.vhd": _top(
        "  process\n    function f(x : integer) return integer is begin return 2; end;\n"
        "  begin\n    s <= f(1);\n    wait;\n  end process;\n",
        uses="", decls="  function f(x : integer) return integer is begin return 1; end;\n")})
    (edge,) = _calls(nested)
    assert not edge.is_resolved
