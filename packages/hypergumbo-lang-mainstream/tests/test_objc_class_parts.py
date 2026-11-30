# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objc.py
"""One Objective-C class in one file is one symbol; a named category is its
own (WI-juzit, decision C3).

Objective-C has one namespace of classes, and the analyzer minted a class
symbol per ``@interface``, class extension (``@interface Foo ()``),
category and ``@implementation``, all named ``Foo`` with one pre-split
stable id: in a file they tied and were told apart by order.

- A named category (``@interface Foo (Extra)``, ``@implementation Foo
  (Extra)``) keeps its own symbol, still named ``Foo`` (the category in
  ``meta["category"]``), and its stable id hashes ``Foo(Extra)``.
- The ``@interface``, class extension and ``@implementation`` of a class in
  one file are one symbol: the first part's, which keeps its id. The others'
  base classes join it, and a send in a removed part's body is drawn from
  it.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.objc import analyze_objc

_CAT = """\
@interface Foo ()
@property int x;
@end
@interface Foo (Extra)
- (void)more;
@end
@implementation Foo
- (int)run { return 1; }
@end
@implementation Foo (Extra)
- (void)more {}
@end
"""


def _classes(root: Path, text: str, rel: str = "a.m") -> list:
    root.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)
    return sorted(
        (s for s in analyze_objc(root).symbols if s.kind == "class"),
        key=lambda s: s.span.start_line,
    )


def test_a_named_category_is_its_own_symbol_with_its_name_hashed(tmp_path: Path) -> None:
    classes = _classes(tmp_path, _CAT)
    # The class extension and the @implementation are one symbol (the merge,
    # test_objc_class_merge.py); the category's two parts are another.
    assert [(s.span.start_line, s.name) for s in classes] == [(1, "Foo"), (4, "Foo")]
    cats = [s for s in classes if (s.meta or {}).get("category") == "Extra"]
    plain = [s for s in classes if not (s.meta or {}).get("category")]
    assert [s.span.start_line for s in cats] == [4]
    assert not {s.stable_id for s in cats} & {s.stable_id for s in plain}


def test_the_category_name_is_what_is_hashed(tmp_path: Path) -> None:
    """Control: renaming the category moves the category's id, not the
    class's; two categories of one class do not tie."""
    def ids(root: Path, text: str) -> dict[tuple[int, str], str | None]:
        return {
            (s.span.start_line, (s.meta or {}).get("category") or ""): s.stable_id
            for s in _classes(root, text)
        }

    two = "@interface Foo\n@end\n@interface Foo (A)\n@end\n@interface Foo (B)\n@end\n"
    first = ids(tmp_path / "a", two)
    renamed = ids(tmp_path / "b", two.replace("(B)", "(C)"))
    assert len(set(first.values())) == 3
    assert first[(1, "")] == renamed[(1, "")] and first[(3, "A")] == renamed[(3, "A")]
    assert first[(5, "B")] != renamed[(5, "C")]
