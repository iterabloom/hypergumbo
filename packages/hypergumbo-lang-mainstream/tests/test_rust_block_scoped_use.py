# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/rust.py
"""A ``use`` inside a block binds its names in that block only.

Rust scopes a ``use`` declared in a block (a function body) to the block.
The analyzer kept one alias table per file, so two functions that each wrote
``use ... as Separator`` shared one meaning: the later ``use`` in the file won,
and a call in the other function was named after a type it never used
(ripgrep ``crates/core/flags/defs.rs``: ``Separator::disabled()`` under
``use ...::ContextSeparator as Separator`` was named
``FieldMatchSeparator::disabled``).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.rust import (
    _extract_use_aliases,
    _rust_scoped_use_aliases,
    _rust_use_bindings,
    analyze_rust,
)

_SEPS = """\
pub struct ContextSeparator;
impl ContextSeparator { pub fn disabled() -> ContextSeparator { ContextSeparator } }
pub struct FieldMatchSeparator;
impl FieldMatchSeparator { pub fn disabled() -> FieldMatchSeparator { FieldMatchSeparator } }
"""

_MAIN = """\
mod seps;
use crate::seps::FieldMatchSeparator as Top;
fn context() {
    use crate::seps::ContextSeparator as Separator;
    let _ = Separator::disabled();
    {
        use crate::seps::FieldMatchSeparator as Separator;
        let _ = Separator::disabled();
    }
}
fn field() {
    use crate::seps::FieldMatchSeparator as Separator;
    let _ = Separator::disabled();
}
fn top() { let _ = Top::disabled(); }
fn main() { context(); field(); top(); }
"""


def _crate(tmp_path: Path) -> Path:
    root = tmp_path / "crate"
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text('[package]\nname = "fx"\nversion = "0.1.0"\nedition = "2021"\n')
    (root / "src" / "seps.rs").write_text(_SEPS)
    (root / "src" / "main.rs").write_text(_MAIN)
    return root


def _disabled_calls(root: Path) -> dict[tuple[str, int], str]:
    result = analyze_rust(root)
    return {
        (e.src.split(":")[-2], e.line): e.dst
        for e in result.edges
        if e.edge_type == "calls" and e.src.split(":")[1] == "src/main.rs" and "disabled" in e.dst
    }


def test_each_block_sees_its_own_use(tmp_path: Path) -> None:
    calls = _disabled_calls(_crate(tmp_path))
    # Reach: every call to disabled() emitted an edge.
    assert set(calls) == {("context", 5), ("context", 8), ("field", 13), ("top", 15)}, calls
    assert "ContextSeparator" in calls[("context", 5)], calls
    # The inner block's own use wins inside it.
    assert "FieldMatchSeparator" in calls[("context", 8)], calls
    assert "FieldMatchSeparator" in calls[("field", 13)], calls


def _parse(text: str):  # type: ignore[no-untyped-def]
    import tree_sitter
    import tree_sitter_rust

    source = text.encode()
    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_rust.language()))
    return parser.parse(source), source


def _call_in(tree, source: bytes, function: str):  # type: ignore[no-untyped-def]
    """The first call expression in the body of ``fn function``."""
    from hypergumbo_core.analyze.base import iter_tree

    for node in iter_tree(tree.root_node):
        if node.type == "function_item" and source[
            node.child_by_field_name("name").start_byte:node.child_by_field_name("name").end_byte
        ].decode() == function:
            return next(n for n in iter_tree(node) if n.type == "call_expression")
    raise AssertionError(function)


def test_module_level_aliases_reach_every_function_whatever_their_order() -> None:
    """Control: a module-scope ``use`` names its type in every function, one
    written after the function included; a block's ``use`` stays in its block."""
    text = _MAIN + "use crate::seps::ContextSeparator as Late;\n"
    tree, source = _parse(text)
    module = _extract_use_aliases(tree, source)
    assert module == {
        "Top": "crate::seps::FieldMatchSeparator", "Late": "crate::seps::ContextSeparator",
    }, module
    scoped = _rust_scoped_use_aliases(tree, source, module)
    top = scoped.at(_call_in(tree, source, "top"))
    assert top.get("Top") == "crate::seps::FieldMatchSeparator", top
    assert top.get("Late") == "crate::seps::ContextSeparator", top
    assert "Separator" not in top, top
    field = scoped.at(_call_in(tree, source, "field"))
    assert field.get("Separator") == "crate::seps::FieldMatchSeparator", field
    assert field.get("Top") == "crate::seps::FieldMatchSeparator", field


def test_the_file_table_holds_module_level_uses_only(tmp_path: Path) -> None:
    """The per-file binding table the linkers read keeps one meaning per name,
    so a block's ``use`` does not enter it."""
    tree, source = _parse(_MAIN)
    named = {local: path for kind, local, path, _ in _rust_use_bindings(tree.root_node, source) if kind == "use"}
    assert named == {"Top": "crate::seps::FieldMatchSeparator"}, named
