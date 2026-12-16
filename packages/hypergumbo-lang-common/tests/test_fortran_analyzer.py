# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for Fortran analyzer using tree-sitter-fortran.

Tests verify that the analyzer correctly extracts:
- Module definitions
- Program definitions
- Function definitions
- Subroutine definitions
- Derived type definitions
- Use statements (imports)
"""

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.ir import PASS_VERSION
from hypergumbo_core import __version__
from hypergumbo_lang_common.fortran import (
    PASS_ID,
    analyze_fortran_files,
    find_fortran_files,
)

def test_pass_metadata():
    """Verify pass ID and version are set correctly."""
    assert PASS_ID == "fortran"
    assert PASS_VERSION == __version__

def test_analyze_module(tmp_path):
    """Test detection of module definitions."""
    fortran_file = tmp_path / "mymodule.f90"
    fortran_file.write_text("""
module matrix_ops
    implicit none
contains
    subroutine dummy()
    end subroutine
end module matrix_ops
""")
    result = analyze_fortran_files(tmp_path)

    assert not result.skipped
    modules = [s for s in result.symbols if s.kind == "module"]
    assert len(modules) >= 1
    assert modules[0].name == "matrix_ops"
    assert modules[0].language == "fortran"

def test_analyze_program(tmp_path):
    """Test detection of program definitions."""
    fortran_file = tmp_path / "main.f90"
    fortran_file.write_text("""
program hello_world
    implicit none
    print *, "Hello, World!"
end program hello_world
""")
    result = analyze_fortran_files(tmp_path)

    programs = [s for s in result.symbols if s.kind == "program"]
    assert len(programs) >= 1
    assert programs[0].name == "hello_world"

def test_analyze_function(tmp_path):
    """Test detection of function definitions."""
    fortran_file = tmp_path / "funcs.f90"
    fortran_file.write_text("""
function add_numbers(a, b) result(c)
    real, intent(in) :: a, b
    real :: c
    c = a + b
end function add_numbers
""")
    result = analyze_fortran_files(tmp_path)

    functions = [s for s in result.symbols if s.kind == "function"]
    assert len(functions) >= 1
    assert functions[0].name == "add_numbers"

def test_analyze_subroutine(tmp_path):
    """Test detection of subroutine definitions."""
    fortran_file = tmp_path / "subs.f90"
    fortran_file.write_text("""
subroutine calculate_sum(a, b, result)
    real, intent(in) :: a, b
    real, intent(out) :: result
    result = a + b
end subroutine calculate_sum
""")
    result = analyze_fortran_files(tmp_path)

    subroutines = [s for s in result.symbols if s.kind == "subroutine"]
    assert len(subroutines) >= 1
    assert subroutines[0].name == "calculate_sum"

def test_analyze_type(tmp_path):
    """Test detection of derived type definitions."""
    fortran_file = tmp_path / "types.f90"
    fortran_file.write_text("""
module my_types
    type :: particle
        real :: x, y, z
        real :: mass
    end type particle
end module my_types
""")
    result = analyze_fortran_files(tmp_path)

    types = [s for s in result.symbols if s.kind == "type"]
    assert len(types) >= 1
    assert types[0].name == "particle"

def test_analyze_use_statement(tmp_path):
    """Test detection of use (import) statements."""
    fortran_file = tmp_path / "main.f90"
    fortran_file.write_text("""
program main
    use matrix_ops
    use iso_fortran_env
    implicit none
end program main
""")
    result = analyze_fortran_files(tmp_path)

    imports = [e for e in result.edges if e.edge_type == "imports"]
    assert len(imports) >= 2

def test_analyze_subroutine_call(tmp_path):
    """Test detection of subroutine calls."""
    fortran_file = tmp_path / "caller.f90"
    fortran_file.write_text("""
program main
    implicit none
    real :: a, b, c
    call calculate_sum(a, b, c)
end program main
""")
    result = analyze_fortran_files(tmp_path)

    calls = [e for e in result.edges if e.edge_type == "calls"]
    assert len(calls) >= 1

def test_find_fortran_files(tmp_path):
    """Test that Fortran files are discovered correctly."""
    (tmp_path / "main.f90").write_text("program main\nend program")
    (tmp_path / "module.f").write_text("module test\nend module")
    (tmp_path / "sub.f95").write_text("subroutine test()\nend")
    (tmp_path / "func.f03").write_text("function test()\nend")
    (tmp_path / "not_fortran.txt").write_text("hello")
    (tmp_path / "subdir").mkdir()
    (tmp_path / "subdir" / "sub.f90").write_text("program sub\nend")

    files = list(find_fortran_files(tmp_path))
    # Should find .f, .f90, .f95, .f03 files
    assert len(files) >= 5

def test_analyze_empty_directory(tmp_path):
    """Test analysis of directory with no Fortran files."""
    result = analyze_fortran_files(tmp_path)

    assert not result.skipped
    assert len(result.symbols) == 0
    assert len(result.edges) == 0

def test_analysis_run_metadata(tmp_path):
    """Test that AnalysisRun metadata is correctly set."""
    fortran_file = tmp_path / "test.f90"
    fortran_file.write_text("program test\nend program")

    result = analyze_fortran_files(tmp_path)

    assert result.run is not None
    assert result.run.pass_id == PASS_ID
    assert result.run.version == PASS_VERSION
    assert result.run.files_analyzed >= 1
    assert result.run.duration_ms >= 0

def test_syntax_error_handling(tmp_path):
    """Test that syntax errors don't crash the analyzer."""
    fortran_file = tmp_path / "broken.f90"
    fortran_file.write_text("program broken {{{{")

    # Should not raise an exception
    result = analyze_fortran_files(tmp_path)

    # Result should still be valid
    assert isinstance(result, AnalysisResult)

def test_span_information(tmp_path):
    """Test that span information is correct."""
    fortran_file = tmp_path / "span.f90"
    fortran_file.write_text("""program test
    implicit none
end program test
""")
    result = analyze_fortran_files(tmp_path)

    programs = [s for s in result.symbols if s.kind == "program"]
    assert len(programs) >= 1

    # Check span
    assert programs[0].span.start_line >= 1
    assert programs[0].span.end_line >= programs[0].span.start_line

def test_tree_sitter_not_available():
    """Test graceful degradation when tree-sitter is not available."""
    from hypergumbo_lang_common.fortran import is_fortran_tree_sitter_available

    # The function should return a boolean
    result = is_fortran_tree_sitter_available()
    assert isinstance(result, bool)

def test_multiple_fortran_files(tmp_path):
    """Test analysis across multiple Fortran files."""
    (tmp_path / "module.f90").write_text("""
module mymod
    implicit none
end module mymod
""")
    (tmp_path / "main.f90").write_text("""
program main
    use mymod
    implicit none
end program main
""")

    result = analyze_fortran_files(tmp_path)

    modules = [s for s in result.symbols if s.kind == "module"]
    programs = [s for s in result.symbols if s.kind == "program"]
    assert len(modules) >= 1
    assert len(programs) >= 1

def test_complete_fortran_structure(tmp_path):
    """Test a complete Fortran code structure."""
    fortran_file = tmp_path / "complete.f90"
    fortran_file.write_text("""
module physics
    implicit none

    type :: vector3
        real :: x, y, z
    end type vector3

contains

    function cross_product(a, b) result(c)
        type(vector3), intent(in) :: a, b
        type(vector3) :: c
        c%x = a%y * b%z - a%z * b%y
        c%y = a%z * b%x - a%x * b%z
        c%z = a%x * b%y - a%y * b%x
    end function cross_product

    subroutine normalize(v)
        type(vector3), intent(inout) :: v
        real :: mag
        mag = sqrt(v%x**2 + v%y**2 + v%z**2)
        v%x = v%x / mag
        v%y = v%y / mag
        v%z = v%z / mag
    end subroutine normalize

end module physics

program main
    use physics
    implicit none
    type(vector3) :: a, b, c
    c = cross_product(a, b)
    call normalize(c)
end program main
""")
    result = analyze_fortran_files(tmp_path)

    # Check for expected symbol kinds
    kinds = {s.kind for s in result.symbols}
    assert "module" in kinds
    assert "type" in kinds
    assert "function" in kinds
    assert "subroutine" in kinds
    assert "program" in kinds

class TestFortranImportAliases:
    """Tests for Fortran import alias tracking (ADR-0007)."""

    def test_extracts_use_alias(self, tmp_path):
        """Tracks use ... only: alias => original as alias mapping."""
        from hypergumbo_lang_common.fortran import _extract_use_aliases
        import tree_sitter
        import tree_sitter_fortran

        source = b"""program main
    use linear_algebra, only: my_solve => solve
    use std_io, only: print_msg, my_read => read
end program main
"""
        lang = tree_sitter.Language(tree_sitter_fortran.language())
        parser = tree_sitter.Parser(lang)
        tree = parser.parse(source)

        aliases = _extract_use_aliases(tree.root_node, source)

        # Should track aliased imports
        assert "my_solve" in aliases
        assert aliases["my_solve"] == "linear_algebra.solve"
        assert "my_read" in aliases
        assert aliases["my_read"] == "std_io.read"
        # Non-aliased imports should not be tracked
        assert "print_msg" not in aliases

    def test_alias_provides_path_hint_for_disambiguation(self, tmp_path):
        """Import aliases help disambiguate calls when same name exists in multiple modules."""
        # Create two modules with identically-named subroutines
        (tmp_path / "math_ops.f90").write_text("""
module math_ops
contains
    subroutine calculate(x, y, result)
        real, intent(in) :: x, y
        real, intent(out) :: result
        result = x + y
    end subroutine calculate
end module math_ops
""")
        (tmp_path / "physics_ops.f90").write_text("""
module physics_ops
contains
    subroutine calculate(mass, velocity, result)
        real, intent(in) :: mass, velocity
        real, intent(out) :: result
        result = 0.5 * mass * velocity * velocity
    end subroutine calculate
end module physics_ops
""")
        # Use one with alias
        (tmp_path / "main.f90").write_text("""
program main
    use math_ops, only: add => calculate
    use physics_ops, only: kinetic => calculate
    implicit none
    real :: r
    call add(1.0, 2.0, r)
    call kinetic(10.0, 5.0, r)
end program main
""")

        result = analyze_fortran_files(tmp_path)

        # The aliases should help with path hints
        calls = [e for e in result.edges if e.edge_type == "calls"]
        assert len(calls) >= 2

class TestFortranSignatureExtraction:
    """Tests for Fortran function/subroutine signature extraction."""

    def test_function_with_result_signature(self, tmp_path):
        """Extracts signature from a function with result variable."""
        from hypergumbo_lang_common.fortran import analyze_fortran_files

        (tmp_path / "calculator.f90").write_text("""
function add(x, y) result(z)
    integer, intent(in) :: x, y
    integer :: z
    z = x + y
end function add
""")
        result = analyze_fortran_files(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "add"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(x, y): integer"

    def test_subroutine_signature(self, tmp_path):
        """Extracts signature from subroutine (no return type)."""
        from hypergumbo_lang_common.fortran import analyze_fortran_files

        (tmp_path / "logger.f90").write_text("""
subroutine log_message(message)
    character(len=*), intent(in) :: message
    print *, message
end subroutine log_message
""")
        result = analyze_fortran_files(tmp_path)
        subs = [s for s in result.symbols if s.kind == "subroutine" and s.name == "log_message"]
        assert len(subs) == 1
        assert subs[0].signature == "(message)"

    def test_function_no_params_signature(self, tmp_path):
        """Extracts signature from a function with no parameters."""
        from hypergumbo_lang_common.fortran import analyze_fortran_files

        (tmp_path / "getter.f90").write_text("""
function get_zero() result(z)
    integer :: z
    z = 0
end function get_zero
""")
        result = analyze_fortran_files(tmp_path)
        funcs = [s for s in result.symbols if s.kind == "function" and s.name == "get_zero"]
        assert len(funcs) == 1
        assert funcs[0].signature == "(): integer"


class TestFortranCyclomaticComplexity:
    """INV-loguk slice C: callable Fortran symbols (function + subroutine) carry
    non-null CC + LOC. Real-grammar verification (if/elseif/do_loop/case +
    .and./.or.)."""

    def test_branchy_function_has_cc_and_loc(self, tmp_path) -> None:
        (tmp_path / "m.f90").write_text("""module m
contains
  integer function compute(a, b, n)
    integer :: a, b, n, i, acc
    acc = 0
    if (a > 0 .and. b > 0) then
      acc = a + b
    else if (a < 0 .or. b < 0) then
      acc = a - b
    end if
    do i = 1, n
      acc = acc + i
    end do
    do while (acc > 100)
      acc = acc - 1
    end do
    select case (n)
    case (1)
      acc = acc + 1
    case (2)
      acc = acc + 2
    case default
      acc = acc + 3
    end select
    compute = acc
  end function compute
end module m
""")
        result = analyze_fortran_files(tmp_path)
        fn = next(s for s in result.symbols if s.kind == "function" and s.name == "compute")
        # base 1 + if + elseif + 2 do_loop + 3 case + .and. + .or. = 10
        assert fn.cyclomatic_complexity == 10
        assert fn.line_span is not None and fn.line_span >= 4

    def test_subroutine_has_cc_and_loc(self, tmp_path) -> None:
        (tmp_path / "s.f90").write_text("""module m
contains
  subroutine sideeffect(x)
    integer :: x
    if (x > 0) then
      x = x + 1
    end if
  end subroutine sideeffect
end module m
""")
        result = analyze_fortran_files(tmp_path)
        sub = next(s for s in result.symbols if s.kind == "subroutine" and s.name == "sideeffect")
        # base 1 + 1 if = 2
        assert sub.cyclomatic_complexity == 2
        assert sub.line_span is not None

    def test_callables_non_null_non_callables_null(self, tmp_path) -> None:
        (tmp_path / "p.f90").write_text("""module mymod
  integer :: x
contains
  integer function f(a)
    integer :: a
    f = a
  end function f
end module mymod
""")
        result = analyze_fortran_files(tmp_path)
        callables = [s for s in result.symbols if s.kind in ("function", "subroutine")]
        assert callables
        for s in callables:
            assert s.cyclomatic_complexity is not None, (s.kind, s.name)
            assert s.line_span is not None, (s.kind, s.name)
        for s in result.symbols:
            if s.kind not in ("function", "subroutine"):
                assert s.cyclomatic_complexity is None, (s.kind, s.name)


def test_a_procedure_takes_the_shape_of_its_body(tmp_path) -> None:
    """WI-gifak: a function's or subroutine's shape covers its body (one
    signature, two bodies, two shapes); a procedure declared in an interface
    block has no body and no shape."""
    (tmp_path / "shape.f90").write_text(
        "module m\n"
        "  interface\n"
        "    subroutine ext(y)\n"
        "      real :: y\n"
        "    end subroutine ext\n"
        "  end interface\n"
        "contains\n"
        "  subroutine up(y)\n"
        "    real :: y\n"
        "    if (y > 1) then\n"
        "      y = 1\n"
        "    end if\n"
        "  end subroutine up\n"
        "  subroutine down(y)\n"
        "    real :: y\n"
        "    y = 2\n"
        "  end subroutine down\n"
        "  integer function f(x)\n"
        "    integer :: x\n"
        "    f = x\n"
        "  end function f\n"
        "end module m\n"
    )
    by_name = {s.name: s for s in analyze_fortran_files(tmp_path).symbols}
    assert by_name["up"].shape_id and by_name["down"].shape_id and by_name["f"].shape_id
    assert by_name["up"].shape_id != by_name["down"].shape_id
    assert by_name["ext"].shape_id is None
    assert by_name["m"].shape_id is None
