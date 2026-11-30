# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objc.py
"""What the Objective-C analyzer binds itself and what it reports (ADR-0064, batch 5d).

Objective-C has one flat namespace of classes and no overloading: a method is
its class, its selector and its side (``-`` instance, ``+`` class). The
analyzer binds a send only on what the language gives in hand:

* ``[self sel]``: the class the send is written in (by position) and its
  method of the caller's side that THIS file declares (``own_type``);
* ``[Foo sel]``: the class method ``+sel`` of ``Foo`` that THIS file declares
  (``qualified``).

Every other send goes out as an unresolved stub with its facts, and the shared
linkers decide through the file's table (an empty one, of namespaces):
``enclosing_class`` (with ``super_receiver`` for ``super``), ``qualifier`` for
a class message, ``receiver_type_hint`` for a receiver whose class the code
states, nothing for ``id``.

The first part pins each route at the analyzer; the second runs the whole
pipeline with a NAMESAKE in another class or file beside each target, so that
a bind by selector would show as wrong or as a tie.
"""
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.import_scope import MODULES_ARE_NAMESPACES
from hypergumbo_core.ir import Edge, Symbol
from hypergumbo_lang_mainstream.objc import analyze_objc


def _analyze(root: Path, files: dict[str, str]):
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return analyze_objc(root)


def _calls(root: Path, files: dict[str, str]) -> tuple[dict[str, Symbol], list[Edge]]:
    """Symbols by id, and the call edges."""
    result = _analyze(root, files)
    return {s.id: s for s in result.symbols}, [e for e in result.edges if e.edge_type == "calls"]


def _at(edges: list[Edge], line: int, path: str = "a.m") -> Edge:
    """The one call edge written on ``line`` of ``path``."""
    found = [e for e in edges if e.line == line and f"/{path}:" in e.src]
    assert len(found) == 1, [(e.line, e.src, e.dst, e.meta) for e in edges]
    return found[0]


# --- sends to self, super and a class: the analyzer's own binds ------------------------------


def test_a_send_to_self_binds_the_own_class_method_of_this_file(tmp_path: Path) -> None:
    """The definition, not the class extension's declaration of the same
    method; the class of the send by position, not another class of the file
    that declares the selector too (the file's table by selector, last
    declared wins, answered ``[self helper]`` with ``Other.helper``)."""
    symbols, edges = _calls(tmp_path, {"a.m": (
        "@interface K ()\n"            # 1
        "- (void)helper;\n"
        "@end\n"
        "@implementation K\n"
        "- (void)go {\n"               # 5
        "    [self helper];\n"
        "}\n"
        "- (void)helper {\n"
        "}\n"
        "@end\n"                       # 10
        "@implementation Other\n"
        "- (void)helper {\n"
        "}\n"
        "@end\n"
    )})
    edge = _at(edges, 6)
    target = symbols[edge.dst]
    assert (target.name, target.span.start_line, edge.resolved_by) == ("K.helper", 8, "own_type")
    assert edge.evidence_type == "message_send"


def test_the_side_of_the_caller_chooses_between_minus_and_plus(tmp_path: Path) -> None:
    """``-m`` and ``+m`` share ``Symbol.name`` (``K.make``); ``self`` in a
    class method is the class, so ``[self make]`` there is ``+make``."""
    symbols, edges = _calls(tmp_path, {"a.m": (
        "@implementation K\n"          # 1
        "- (void)make {\n"
        "}\n"
        "+ (void)make {\n"
        "}\n"                          # 5
        "+ (void)build {\n"
        "    [self make];\n"
        "}\n"
        "- (void)run {\n"
        "    [self make];\n"           # 10
        "}\n"
        "@end\n"
    )})
    assert symbols[_at(edges, 7).dst].span.start_line == 4
    assert symbols[_at(edges, 10).dst].span.start_line == 2


def test_a_send_to_self_s_class_is_a_class_message_to_the_own_class(tmp_path: Path) -> None:
    symbols, edges = _calls(tmp_path, {"a.m": (
        "@implementation K\n"
        "- (void)make {\n"
        "}\n"
        "+ (void)make {\n"
        "}\n"
        "- (void)run {\n"
        "    [[self class] make];\n"
        "    [[self class] other];\n"
        "}\n"
        "@end\n"
    )})
    bound = [e for e in edges if e.line == 7 and e.is_resolved]
    assert [(symbols[e.dst].span.start_line, e.resolved_by) for e in bound] == [(4, "own_type")]
    other = [e for e in edges if e.line == 8 and e.meta["callee_name"] == "other"]
    assert other[0].meta["enclosing_class"] == "K"


def test_a_method_of_the_other_side_only_is_not_bound(tmp_path: Path) -> None:
    _, edges = _calls(tmp_path, {"a.m": (
        "@implementation K\n"
        "- (void)make {\n"
        "}\n"
        "+ (void)build {\n"
        "    [self make];\n"
        "    [K make];\n"
        "}\n"
        "@end\n"
    )})
    own = _at(edges, 5)
    assert (own.is_resolved, own.meta["enclosing_class"]) == (False, "K")
    named = _at(edges, 6)
    assert (named.is_resolved, named.meta["qualifier"]) == (False, "K")


def test_two_definitions_of_one_method_in_a_file_are_not_chosen_between(tmp_path: Path) -> None:
    _, edges = _calls(tmp_path, {"a.m": (
        "@implementation K\n"
        "#ifdef A\n"
        "- (void)helper {\n"
        "}\n"
        "#else\n"
        "- (void)helper {\n"
        "}\n"
        "#endif\n"
        "- (void)go {\n"
        "    [self helper];\n"
        "}\n"
        "@end\n"
    )})
    edge = _at(edges, 10)
    assert (edge.is_resolved, edge.meta["enclosing_class"]) == (False, "K")


def test_a_send_to_self_the_file_does_not_answer_names_its_class(tmp_path: Path) -> None:
    _, edges = _calls(tmp_path, {"a.m": (
        "@implementation K\n"
        "- (void)go {\n"
        "    [self polish];\n"
        "    [self setX:1 y:2];\n"
        "}\n"
        "@end\n"
        "@implementation Other\n"
        "- (void)polish {\n"
        "}\n"
        "- (void)setX:(int)x y:(int)y {\n"
        "}\n"
        "@end\n"
    )})
    for line, selector in ((3, "polish"), (4, "setX:y:")):
        edge = _at(edges, line)
        assert edge.is_resolved is False
        assert edge.meta["enclosing_class"] == "K"
        assert edge.meta["callee_name"] == selector
        assert edge.meta["call_construct"] == "method"
        assert "super_receiver" not in edge.meta
        assert "receiver_type_hint" not in edge.meta


def test_a_keyword_selector_keeps_its_colons_where_the_id_cannot(tmp_path: Path) -> None:
    """The id's name slot folds ``:`` to ``.`` (``make_symbol_id``): the
    selector's lossless home is ``meta["callee_name"]``, which the
    inherited-calls linker reads (the pipeline tests below)."""
    _, edges = _calls(tmp_path, {"a.m": (
        "@implementation K\n"
        "- (void)go {\n"
        "    [self setX:1 y:2];\n"
        "}\n"
        "@end\n"
    )})
    edge = _at(edges, 3)
    assert edge.dst == "objc:external:0-0:setX.y.:unresolved"
    assert edge.meta["callee_name"] == "setX:y:"


def test_super_names_the_class_it_is_written_in(tmp_path: Path) -> None:
    """``[super helper]`` never means the class's own ``helper``, which the
    file defines."""
    _, edges = _calls(tmp_path, {"a.m": (
        "@implementation K\n"
        "- (void)helper {\n"
        "    [super helper];\n"
        "}\n"
        "@end\n"
    )})
    edge = _at(edges, 3)
    assert edge.is_resolved is False
    assert (edge.meta["enclosing_class"], edge.meta["super_receiver"]) == ("K", True)


def test_a_class_message_binds_the_class_method_of_this_file(tmp_path: Path) -> None:
    symbols, edges = _calls(tmp_path, {"a.m": (
        "@implementation Svc\n"
        "+ (void)make {\n"
        "}\n"
        "@end\n"
        "@implementation K\n"
        "- (void)go {\n"
        "    [Svc make];\n"
        "}\n"
        "+ (void)make {\n"
        "}\n"
        "@end\n"
    )})
    edge = _at(edges, 7)
    assert (symbols[edge.dst].name, symbols[edge.dst].span.start_line) == ("Svc.make", 2)
    assert edge.resolved_by == "qualified"


def test_a_class_message_the_file_does_not_answer_is_qualified(tmp_path: Path) -> None:
    """A project class of another file: ``qualifier`` only; a library class:
    the module slot too (the IO catalogue keys its rows by class)."""
    _, edges = _calls(tmp_path, {
        "svc.m": "@implementation Svc\n+ (void)make {\n}\n@end\n",
        "a.m": (
            "@implementation K\n"
            "- (void)go {\n"
            "    [Svc make];\n"
            "    [NSFileManager defaultManager];\n"
            "}\n"
            "@end\n"
        ),
    })
    project = _at(edges, 3)
    assert (project.dst, project.meta["qualifier"]) == ("objc:external:0-0:make:unresolved", "Svc")
    assert project.dst_ref is None
    assert "enclosing_class" not in project.meta
    library = _at(edges, 4)
    assert library.dst == "objc:NSFileManager:0-0:defaultManager:unresolved"
    assert library.meta["qualifier"] == "NSFileManager"
    assert library.dst_ref is not None and library.dst_ref.module_path == "NSFileManager"


def test_a_capitalised_local_is_a_variable_not_a_class(tmp_path: Path) -> None:
    _, edges = _calls(tmp_path, {"a.m": (
        "@implementation K\n"
        "- (void)go {\n"
        "    Svc *Item = nil;\n"
        "    [Item make];\n"
        "}\n"
        "@end\n"
    )})
    edge = _at(edges, 4)
    assert edge.meta["receiver_type_hint"] == "Svc"
    assert "qualifier" not in edge.meta


# --- typed receivers ----------------------------------------------------------------------------


def test_every_declared_receiver_carries_its_class_and_no_enclosing_class(tmp_path: Path) -> None:
    _, edges = _calls(tmp_path, {
        "k.h": (
            "@interface K : NSObject {\n"
            "    Store *_store;\n"
            "}\n"
            "@property (nonatomic, strong) Cache *cache;\n"
            "@end\n"
        ),
        "a.m": (
            "@implementation K {\n"         # 1
            "    Pool *pool;\n"
            "}\n"
            "- (void)go:(Conn *)param {\n"
            "    Local *local = nil;\n"     # 5
            "    [local a];\n"
            "    [param b];\n"
            "    [_store c];\n"
            "    [pool d];\n"
            "    [_cache e];\n"             # 10
            "    [self.cache f];\n"
            "    [self run:^(Data *d) { [d g]; }];\n"
            "}\n"
            "@end\n"
        ),
    })
    for line, selector, declared in (
        (6, "a", "Local"), (7, "b", "Conn"), (8, "c", "Store"), (9, "d", "Pool"),
        (10, "e", "Cache"), (11, "f", "Cache"),
    ):
        edge = _at(edges, line)
        assert (edge.meta["callee_name"], edge.meta["receiver_type_hint"]) == (selector, declared)
        assert "enclosing_class" not in edge.meta
        # An undeclared class is not the repository's: it is the module.
        assert edge.dst == f"objc:{declared}:0-0:{selector}:unresolved"
    block = [e for e in edges if e.line == 12 and e.meta["callee_name"] == "g"]
    assert len(block) == 1 and block[0].meta["receiver_type_hint"] == "Data"


def test_an_ivar_or_a_self_property_has_no_class_outside_a_method(tmp_path: Path) -> None:
    """An ivar declared ``id`` or ``int`` has no class; a C function has no
    ``self`` and no ivars, even inside the ``@implementation``."""
    _, edges = _calls(tmp_path, {"a.m": (
        "@implementation K {\n"
        "    id _any;\n"
        "    int _n;\n"
        "    Store *_store;\n"
        "}\n"
        "static void inside(void) {\n"
        "    [_store a];\n"
        "    [w.cache b];\n"
        "}\n"
        "- (void)go {\n"
        "    [_any c];\n"
        "}\n"
        "@end\n"
    )})
    for line in (7, 8, 11):
        assert "receiver_type_hint" not in _at(edges, line).meta


def test_an_alloc_new_or_init_result_is_an_object_of_the_receiver_s_class(tmp_path: Path) -> None:
    """clang's related result types: ``[[Svc alloc] initWithX:1]`` is an
    ``Svc``, whatever ``initWithX:`` declares or wherever ``alloc`` is
    declared; ``self`` in a class method is the class. ``initialize`` is not
    of the ``init`` family, and ``[self other]`` returns what nobody
    registered."""
    _, edges = _calls(tmp_path, {"a.m": (
        "@implementation K\n"
        "+ (void)build {\n"
        "    [[[Svc alloc] initWithX:1] a];\n"
        "    [[Svc new] b];\n"
        "    [[[self alloc] init] c];\n"
        "    [[Svc initialize] d];\n"
        "    [[self other] e];\n"
        "}\n"
        "@end\n"
    )})
    hints = {e.meta["callee_name"]: e.meta.get("receiver_type_hint") for e in edges if e.line >= 3}
    assert {k: hints[k] for k in "abcde"} == {"a": "Svc", "b": "Svc", "c": "K", "d": None, "e": None}


def test_an_untyped_receiver_carries_no_facts(tmp_path: Path) -> None:
    _, edges = _calls(tmp_path, {"a.m": (
        "@implementation K\n"
        "- (void)go:(id)x {\n"
        "    [x execute];\n"
        "    [(K *)x execute];\n"
        "}\n"
        "- (void)execute {\n"
        "}\n"
        "@end\n"
    )})
    for line in (3, 4):
        edge = _at(edges, line)
        assert edge.dst == "objc:external:0-0:execute:unresolved"
        assert set(edge.meta) == {"callee_name", "call_construct"}


def test_a_project_class_receiver_rides_in_the_hint_only(tmp_path: Path) -> None:
    _, edges = _calls(tmp_path, {
        "store.m": "@implementation Store\n- (void)flush {\n}\n@end\n",
        "a.m": (
            "@implementation K\n"
            "- (void)go:(Store *)s {\n"
            "    [s flush];\n"
            "}\n"
            "@end\n"
        ),
    })
    edge = _at(edges, 3)
    assert (edge.dst, edge.meta["receiver_type_hint"]) == ("objc:external:0-0:flush:unresolved", "Store")
    assert edge.dst_ref is None


# --- sends outside every method ------------------------------------------------------------------


def test_a_send_in_a_c_function_has_its_caller_by_position(tmp_path: Path) -> None:
    """A send in a C function is the function's (a symbol since WI-rivin;
    before, the class's inside an ``@implementation``, the file's at file
    scope). They made no edge at all before INV-bamij."""
    symbols, edges = _calls(tmp_path, {"a.m": (
        "@implementation K\n"
        "static void inside(Store *s) {\n"
        "    [s flush];\n"
        "}\n"
        "- (void)go {\n"
        "}\n"
        "@end\n"
        "void outside(void) {\n"
        "    [K go];\n"
        "    [self go];\n"
        "}\n"
    )})
    inside = _at(edges, 3)
    assert (symbols[inside.src].kind, symbols[inside.src].name) == ("function", "inside")
    assert inside.meta["receiver_type_hint"] == "Store"
    outside = _at(edges, 9)
    assert (symbols[outside.src].kind, symbols[outside.src].name) == ("function", "outside")
    assert outside.meta["qualifier"] == "K"
    no_self = _at(edges, 10)
    assert set(no_self.meta) == {"callee_name", "call_construct"}


# --- names and the table --------------------------------------------------------------------------


def test_every_kind_records_its_declared_name_and_keeps_its_name(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {"a.h": (
        "@protocol Greeter\n"
        "- (void)greet:(int)n;\n"
        "@property (nonatomic) int count;\n"
        "@end\n"
        "@interface Foo : NSObject <Greeter>\n"
        "@property (nonatomic, strong) Bar *bar;\n"
        "- (void)setX:(int)x y:(int)y;\n"
        "@end\n"
    )})
    got = {(s.kind, s.name, s.qualified_name) for s in result.symbols}
    assert got == {
        ("protocol", "Greeter", "Greeter"),
        ("method", "greet:", "Greeter.greet:"),
        ("property", "count", "Greeter.count"),
        ("class", "Foo", "Foo"),
        ("property", "Foo.bar", "Foo.bar"),
        ("method", "Foo.setX:y:", "Foo.setX:y:"),
    }


def test_every_objc_file_hands_over_an_empty_table_of_namespaces(tmp_path: Path) -> None:
    result = _analyze(tmp_path, {
        "a.m": '#import "b.h"\n@class Bar;\n@implementation K\n@end\n',
        "b.h": "@interface K : NSObject\n@end\n",
    })
    assert sorted(Path(p).name for p in result.import_scopes) == ["a.m", "b.h"]
    for scope in result.import_scopes.values():
        assert scope.module_kind == MODULES_ARE_NAMESPACES
        assert scope.library_names_screened is False
        assert scope.own_namespace is None
        assert scope.wildcard_modules == ()
        assert scope.named("Bar") is None


# --- the whole pipeline, with a namesake beside each target ---------------------------------------


def _map(root: Path, files: dict[str, str]) -> set[tuple]:
    """(caller's qualified name, line, target's qualified name, mark) of each
    resolved Objective-C call."""
    for rel, text in files.items():
        path = root / "repo" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    out = root / "out.json"
    run_behavior_map(repo_root=root / "repo", out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    nodes = {n["id"]: n for n in data["nodes"]}
    return {
        (nodes[e["src"]].get("qualified_name"), e["line"], nodes[e["dst"]]["qualified_name"],
         (e.get("meta") or {}).get("resolved_by"))
        for e in data["edges"]
        if e["type"] == "calls" and e.get("is_resolved") and e["src"].startswith("objc:")
        and e["dst"] in nodes
    }


_CLASSES = {
    "Base.h": "@interface Base : NSObject\n- (void)ping;\n+ (void)make;\n@end\n",
    "Base.m": (
        '#import "Base.h"\n'
        "@implementation Base\n"
        "- (void)ping {\n"
        "}\n"
        "+ (void)make {\n"
        "}\n"
        "@end\n"
    ),
    "Store.h": '#import "Base.h"\n@interface Store : Base\n- (void)flush;\n@end\n',
    "Store.m": (
        '#import "Store.h"\n'
        "@implementation Store\n"
        "- (void)flush {\n"
        "}\n"
        "- (void)ping {\n"
        "}\n"
        "@end\n"
    ),
    "Store+Extra.m": (
        '#import "Store.h"\n'
        "@implementation Store (Extra)\n"
        "- (void)polish {\n"
        "}\n"
        "@end\n"
    ),
    # The namesakes: the same selectors on unrelated classes of other files.
    "decoy/Stray.m": (
        "@implementation Stray\n"
        "- (void)flush {\n"
        "}\n"
        "- (void)ping {\n"
        "}\n"
        "- (void)polish {\n"
        "}\n"
        "+ (void)make {\n"
        "}\n"
        "- (void)execute {\n"
        "}\n"
        "- (void)length {\n"
        "}\n"
        "- (void)setX:(int)x y:(int)y {\n"
        "}\n"
        "@end\n"
    ),
}

_CALLER = (
    '#import "Store.h"\n'                       # 1
    "@implementation Store (Calls)\n"
    "- (void)viaType:(Store *)s {\n"
    "    [s flush];\n"                          # 4: a typed receiver, class in another file
    "}\n"
    "- (void)viaSelf {\n"
    "    [self polish];\n"                      # 7: own class, a category of another file
    "    [super ping];\n"                       # 8: the parent's, not Store's own ping
    "}\n"
    "+ (void)viaClass {\n"                      # 10
    "    [Base make];\n"                        # 11: a class message, class in another file
    "}\n"
    "- (void)viaUntyped:(id)x {\n"
    "    [x execute];\n"                        # 14: one holder in the tree, receiver untyped
    "}\n"
    "- (void)viaLibrary:(NSString *)str {\n"
    "    [str length];\n"                       # 17: the library's name, declared in the tree too
    "}\n"
    "- (void)viaKeyword:(Store *)s {\n"
    "    [s setX:1 y:2];\n"                     # 20: a keyword selector
    "}\n"
    "@end\n"
)


def test_each_send_reaches_its_class_not_a_namesake(tmp_path: Path) -> None:
    got = _map(tmp_path, {**_CLASSES, "Calls.m": _CALLER})
    assert got == {
        ("Store.viaType:", 4, "Store.flush", "receiver_type"),
        ("Store.viaSelf", 7, "Store.polish", "own_type"),
        ("Store.viaSelf", 8, "Base.ping", "own_type"),
        ("Store.viaClass", 11, "Base.make", "qualified"),
    }


def test_a_keyword_selector_reaches_its_class_s_method(tmp_path: Path) -> None:
    """``[s setX:1 y:2]`` on a receiver typed ``Store``, whose class declares
    ``setX:y:``, beside a namesake ``setX:y:`` on ``Stray``: bound to Store's.
    The stub's id folds the selector to ``setX.y.``; the linker reads the
    callee from ``meta["callee_name"]``, where it is kept whole."""
    store = _CLASSES["Store.h"].replace("- (void)flush;\n", "- (void)flush;\n- (void)setX:(int)x y:(int)y;\n")
    got = _map(tmp_path, {**_CLASSES, "Store.h": store, "Calls.m": _CALLER})
    assert [row for row in got if row[1] == 20] == [
        ("Store.viaKeyword:", 20, "Store.setX:y:", "receiver_type"),
    ]


def test_a_keyword_selector_only_an_ancestor_declares_reaches_the_ancestor(tmp_path: Path) -> None:
    """``setX:y:`` declared on ``Base`` only (``Store : Base``): the walk over
    Store's ancestors finds Base's, not the namesake on ``Stray``."""
    base = _CLASSES["Base.h"].replace("- (void)ping;\n", "- (void)ping;\n- (void)setX:(int)x y:(int)y;\n")
    got = _map(tmp_path, {**_CLASSES, "Base.h": base, "Calls.m": _CALLER})
    assert [row for row in got if row[1] == 20] == [
        ("Store.viaKeyword:", 20, "Base.setX:y:", "receiver_type"),
    ]


def test_a_selector_only_an_ancestor_s_implementation_defines_stays_open(tmp_path: Path) -> None:
    """``setX:y:`` defined only in Base's ``@implementation`` (no ``@interface``
    line): the ``extends`` edge names Base's ``@interface``, the method index
    files the method under the ``@implementation``, and the ancestor walk
    visits only the declaration the edge names. Unresolved, the namesake on
    ``Stray`` not bound either. Pinned so that the walk taking a type's every
    declaration shows here."""
    base_m = _CLASSES["Base.m"].replace("+ (void)make {\n}\n", "+ (void)make {\n}\n- (void)setX:(int)x y:(int)y {\n}\n")
    got = _map(tmp_path, {**_CLASSES, "Base.m": base_m, "Calls.m": _CALLER})
    assert not [row for row in got if row[1] == 20]
