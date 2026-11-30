# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objc.py
"""The ``@interface``, class extension and ``@implementation`` of an
Objective-C class in one file are ONE symbol (WI-juzit, decision C3).

Objective-C has one namespace of classes; the analyzer minted a class symbol
per part, all named ``Foo`` with one pre-split stable id, told apart by
order. The parts of one class (and, apart, of one named category, whose id
hashes its category name) under the same preprocessor branches are now one
symbol: the FIRST part's, which keeps
its stable id (since categories hash their name, the merge renumbers
nothing). The other parts' base classes and protocols join it, its span is
the first part's, and a send written in a removed part's body (outside every
method) is drawn from it. Parts in two files stay two symbols (their ids
differ by path); so do parts under different branches.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.objc import analyze_objc

_ONE_CLASS = """\
@interface Foo : NSObject <P>
@end
@interface Foo () <Q>
@property int x;
@end
@implementation Foo
- (int)run { return [self go]; }
- (int)go { return 1; }
@end
@interface Foo (Extra)
- (void)more;
@end
@implementation Foo (Extra)
- (void)more {}
@end
"""


def _run(root: Path, files: dict[str, str]):  # type: ignore[no-untyped-def]
    root.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        (root / rel).write_text(text)
    return analyze_objc(root)


def test_the_parts_of_one_class_are_one_symbol(tmp_path: Path) -> None:
    result = _run(tmp_path, {"a.m": _ONE_CLASS})
    classes = sorted((s for s in result.symbols if s.kind == "class"), key=lambda s: s.span.start_line)
    assert [(s.name, s.span.start_line, (s.meta or {}).get("category")) for s in classes] == [
        ("Foo", 1, None), ("Foo", 10, "Extra"),
    ]
    foo = classes[0]
    assert sorted((foo.meta or {}).get("base_classes", [])) == ["NSObject", "P", "Q"]
    assert len({s.stable_id for s in classes}) == 2


def test_the_first_part_keeps_its_id(tmp_path: Path) -> None:
    alone = [s for s in _run(tmp_path / "x", {"a.m": "@interface Foo : NSObject <P>\n@end\n"}).symbols
             if s.kind == "class"]
    merged = [s for s in _run(tmp_path / "y", {"a.m": _ONE_CLASS}).symbols
              if s.kind == "class" and not (s.meta or {}).get("category")]
    assert [s.stable_id for s in merged] == [s.stable_id for s in alone]


def test_parts_in_two_files_or_two_branches_stay_apart(tmp_path: Path) -> None:
    result = _run(tmp_path, {
        "Foo.h": "@interface Foo : NSObject\n@end\n",
        "Foo.m": "#import \"Foo.h\"\n@implementation Foo\n- (int)run { return 1; }\n@end\n",
        "b.m": "#ifdef A\n@implementation Bar\n@end\n#else\n@implementation Bar\n@end\n#endif\n",
    })
    by = sorted((s.path.rsplit("/", 1)[-1], s.name) for s in result.symbols if s.kind == "class")
    assert by == [("Foo.h", "Foo"), ("Foo.m", "Foo"), ("b.m", "Bar"), ("b.m", "Bar")]


def test_a_send_in_a_merged_away_part_is_drawn_from_the_class(tmp_path: Path) -> None:
    result = _run(tmp_path, {"a.m": (
        "@interface Foo : NSObject\n@end\n@implementation Foo\n"
        "static id shared = nil;\nint k = [Foo count];\n- (int)go { return 1; }\n@end\n"
    )})
    foo = next(s for s in result.symbols if s.kind == "class")
    sends = [e for e in result.edges if e.edge_type == "calls" and e.line == 5]
    assert sends and {e.src for e in sends} == {foo.id}
