# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/c_family.py
"""``c_family_has_c_linkage``: which C++ / CUDA definitions are written
``extern "C"`` and visible outside their translation unit.

Each case is parsed by the real grammar, C++ and CUDA both (tree-sitter-cuda
extends tree-sitter-cpp), and every definition of the fixture is asserted, so
a rule that answered True or False for everything fails.
"""
from __future__ import annotations

import pytest
import tree_sitter_language_pack as tlp

from hypergumbo_core.analyze.c_family import c_family_declarator, c_family_has_c_linkage

SOURCE = """\
extern "C" {
int api_open(int x) { return x; }
static int api_static(int x) { return x; }
namespace inner { int in_namespace(int x) { return x; } }
namespace { int in_unnamed(int x) { return x; } }
struct Box {
  Box() {}
  ~Box() {}
  int member(int x) { return x; }
  friend int befriended(int x) { return x; }
};
inline int written_inline(int x) { return x; }
MEM_STATIC unsigned macro_before_builtin(int x) { return x; }
MEM_STATIC size_t macro_before_named(int x) { return x; }
template <class T> T templated(T x) { return x; }
/* a comment */ const struct point *returns_struct(int x) { return 0; }
unsigned long long returns_builtin(int x) { return x; }
ns::Handle<int> *returns_qualified(int x) { return 0; }
__attribute__((noinline_hint("x"))) [[nodiscard]] size_t with_attributes(int x) { return x; }
int Box::outside(int x) { return x; }
bool operator==(const Box &a, const Box &b) { return true; }
extern "C++" { int back_to_cpp(int x) { return x; } }
}
extern "C" int api_single(int x) { return x; }
extern "C++" { int not_c(int x) { return x; } }
namespace { extern "C" { int unnamed_outside(int x) { return x; } } }
namespace n { int plain_in_namespace(int x) { return x; } }
int plain_top(int x) { return x; }
#ifdef __cplusplus
extern "C" {
#endif
int in_guarded(int x) { return x; }
#ifdef __cplusplus
}
#endif
int after_guard(int x) { return x; }
"""

EXPECTED = {
    "api_open": True,
    "api_single": True,
    "in_namespace": True,
    "in_guarded": True,
    # The return type may be a struct tag, built-in words or a qualified name,
    # behind a comment, and attributes may stand before it.
    "returns_struct": True,
    "returns_builtin": True,
    "returns_qualified": True,
    "with_attributes": True,
    # Internal linkage, whatever the block says.
    "api_static": False,
    "in_unnamed": False,
    "unnamed_outside": False,
    # A member function's linkage is C++ always, a constructor's included
    # (its name is a plain identifier); a friend defined in a class is not
    # told apart; an operator is no C name; a template has no C linkage.
    "Box": False,
    "~Box": False,
    "befriended": False,
    "templated": False,
    # No symbol is emitted for an inline function unless it is used, and a
    # macro among the specifiers may expand to ``static`` (zstd's MEM_STATIC).
    "written_inline": False,
    "macro_before_builtin": False,
    "macro_before_named": False,
    "member": False,
    "Box::outside": False,
    "operator==": False,
    # The nearest linkage specification decides.
    "back_to_cpp": False,
    "not_c": False,
    # Outside any linkage specification.
    "plain_in_namespace": False,
    "plain_top": False,
    "after_guard": False,
}


@pytest.mark.parametrize("lang", ["cpp", "cuda"])
def test_every_definition_of_the_fixture(lang: str) -> None:
    source = SOURCE.encode()
    found: dict[str, bool] = {}
    stack = [tlp.get_parser(lang).parse(source).root_node]
    while stack:
        node = stack.pop()
        if node.type == "function_definition":
            name = c_family_declarator(node).name
            assert name is not None
            found[source[name.start_byte:name.end_byte].decode()] = (
                c_family_has_c_linkage(node, source))
        stack.extend(node.children)
    assert found == EXPECTED


def test_a_definition_whose_declarator_names_no_function_has_none() -> None:
    """``int PFX(f)(void) {..}`` is a macro the grammar cannot expand: the
    declarator walk names no function, and no linkage is claimed for it."""
    source = b'extern "C" {\nint PFX(cpu_test)(void) { return 0; }\n}\n'
    definitions = []
    stack = [tlp.get_parser("cpp").parse(source).root_node]
    while stack:
        node = stack.pop()
        if node.type == "function_definition":
            definitions.append(node)
        stack.extend(node.children)
    assert len(definitions) == 1
    assert c_family_declarator(definitions[0]).name is None
    assert c_family_has_c_linkage(definitions[0], source) is False
