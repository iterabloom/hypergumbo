# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objc.py
"""After the class-part merge (WI-juzit, decision C3) every member of a
class part is contained by the ONE class symbol its file keeps, and a
category's members by the category's symbol.

The merge keeps the first part's span. In a file that also holds a category
of the class, the containment linker sees two same-file containers named
``Foo`` and, by span, neither holds a member of a merged-away part (the
``@implementation`` after the ``@interface``), so it rooted that member at
the FILE. The analyzer now says where such a member belongs: a ``contains``
edge from the kept class symbol (evidence ``enclosing_scope``), which the
linker leaves alone. A file without a category needs nothing: the linker's
own edges are as they were.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.linkers.containment import link_containment
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_lang_mainstream.objc import analyze_objc

_WITH_CATEGORY = """\
@interface Foo : NSObject
- (int)declared;
@end
@interface Foo (Extra)
- (void)more;
@end
@interface Foo ()
@property int p;
@end
@implementation Foo
- (int)run { return 1; }
@end
@implementation Foo (Extra)
- (void)more {}
@end
"""


def _parents(root: Path, text: str) -> dict[tuple[str, int], tuple[str, int, str | None]]:
    """(member name, line) -> (container kind, line, category) of its contains edge(s)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.m").write_text(text)
    result = analyze_objc(root)
    symbols, edges = list(result.symbols), list(result.edges)
    edges += link_containment(LinkerContext(symbols=symbols, edges=edges, repo_root=root)).edges
    by_id = {s.id: s for s in symbols}
    out: dict[tuple[str, int], tuple[str, int, str | None]] = {}
    for e in edges:
        child = by_id.get(e.dst)
        if e.edge_type != "contains" or child is None or child.kind not in ("method", "property"):
            continue
        parent = by_id[e.src]
        key = (child.name, child.span.start_line)
        assert key not in out, f"{key} has two containers"
        out[key] = (parent.kind, parent.span.start_line, (parent.meta or {}).get("category"))
    return out


def test_every_member_is_contained_by_its_class_or_category(tmp_path: Path) -> None:
    parents = _parents(tmp_path, _WITH_CATEGORY)
    assert parents == {
        ("Foo.declared", 2): ("class", 1, None),
        ("Foo.more", 5): ("class", 4, "Extra"),
        ("Foo.p", 8): ("class", 1, None),
        ("Foo.run", 11): ("class", 1, None),
        ("Foo.more", 14): ("class", 4, "Extra"),
    }


def test_a_file_with_no_category_gets_no_analyzer_contains_edge(tmp_path: Path) -> None:
    """Control: one class, merged, no category: the linker places every
    member, and the analyzer emits no ``contains`` edge."""
    text = "@interface Foo : NSObject\n- (int)declared;\n@end\n@implementation Foo\n- (int)run { return 1; }\n@end\n"
    root = tmp_path / "plain"
    root.mkdir()
    (root / "a.m").write_text(text)
    assert not [e for e in analyze_objc(root).edges if e.edge_type == "contains"]
    assert _parents(tmp_path / "p2", text) == {
        ("Foo.declared", 2): ("class", 1, None),
        ("Foo.run", 5): ("class", 1, None),
    }
