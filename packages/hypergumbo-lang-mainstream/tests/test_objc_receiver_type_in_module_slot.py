# SPDX-License-Identifier: AGPL-3.0-or-later
"""An Objective-C message to a receiver the file DECLARES (``NSFileManager *fm``,
a ``(NSFileManager *)fm`` parameter) carries the declared class in the module
slot, as a class-message receiver (``[NSFileManager defaultManager]``) does
(WI-higob).

Without this a lowercase receiver would take the bare placeholder even when
its type is written two lines up. The catalogue's objc method-kind rows key by
bare class (``NSFileManager``), so a declared type is the whole match. A class
the repo declares is the exception on both arms: it rides in
``receiver_type_hint`` only.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.io_boundary import load_catalog, tag_io_boundaries
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.objc import analyze_objc, is_objc_tree_sitter_available
from test_objc_dst_ref import _check_grammar_or_skip


def _edges(root: Path, src: str) -> list[Edge]:
    _check_grammar_or_skip(is_objc_tree_sitter_available, "objc")
    root.mkdir(parents=True, exist_ok=True)
    (root / "Main.m").write_text(src)
    return analyze_objc(root).edges


def _send(edges: list[Edge], selector: str) -> Edge:
    # The selector's lossless home; the dst's name slot folds ':' to '.'.
    hits = [e for e in edges if e.edge_type == "calls" and not e.is_resolved
            and (e.meta or {}).get("callee_name") == selector]
    assert len(hits) == 1, [e.dst for e in edges if e.edge_type == "calls"]
    return hits[0]


WRAP = "@interface Main : NSObject\n- (void)run;\n@end\n\n@implementation Main\n%s\n@end\n"


class TestDeclaredReceiverCarriesItsClass:
    def test_declared_local(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "l", WRAP % (
            "- (void)run {\n"
            "    NSFileManager *fm = [NSFileManager defaultManager];\n"
            "    [fm fileExistsAtPath:@\"/tmp/x\"];\n"
            "}"
        ))
        e = _send(edges, "fileExistsAtPath:")
        assert e.dst == "objc:NSFileManager:0-0:fileExistsAtPath.:unresolved", e.dst
        assert e.dst_ref is not None and e.dst_ref.module_path == "NSFileManager"
        assert (e.meta or {}).get("receiver_type_hint") == "NSFileManager"
        assert tag_io_boundaries(edges, {"objc": load_catalog("objc")}) >= 1

    def test_declared_parameter(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "p", WRAP % (
            "- (BOOL)check:(NSFileManager *)fm path:(NSString *)p {\n"
            "    return [fm fileExistsAtPath:p];\n"
            "}"
        ))
        assert _send(edges, "fileExistsAtPath:").dst == "objc:NSFileManager:0-0:fileExistsAtPath.:unresolved"

    def test_rebinding_takes_the_new_declaration(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "r", WRAP % (
            "- (void)run {\n"
            "    NSFileManager *x = [NSFileManager defaultManager];\n"
            "    [x fileExistsAtPath:@\"/a\"];\n"
            "}\n"
            "- (void)other {\n"
            "    NSString *x = @\"s\";\n"
            "    [x lengthOfBytesUsingEncoding:4];\n"
            "}"
        ))
        assert _send(edges, "fileExistsAtPath:").dst.split(":")[1] == "NSFileManager"
        assert _send(edges, "lengthOfBytesUsingEncoding:").dst.split(":")[1] == "NSString"


class TestUndeclaredReceiverStaysBare:
    def test_id_local(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "u", WRAP % (
            "- (void)run {\n"
            "    id obj = [self make];\n"
            "    [obj frob];\n"
            "}"
        ))
        e = _send(edges, "frob")
        assert e.dst == "objc:external:0-0:frob:unresolved", e.dst
        assert e.dst_ref is None
        assert "receiver_type_hint" not in (e.meta or {})


class TestCategoriesDoNotMakeProjectClasses:
    def test_category_on_a_framework_class_keeps_the_slot(self, tmp_path: Path) -> None:
        """``@implementation NSData (Extras)`` does not make NSData a project class."""
        _check_grammar_or_skip(is_objc_tree_sitter_available, "objc")
        root = tmp_path / "cat"
        root.mkdir()
        (root / "NSData+Extras.m").write_text(
            "@implementation NSData (Extras)\n- (NSData *)sd_copy { return self; }\n@end\n"
        )
        (root / "Main.m").write_text(WRAP % (
            "- (void)run:(NSData *)d {\n"
            "    [d writeToFile:@\"/tmp/x\" atomically:YES];\n"
            "}"
        ))
        result = analyze_objc(root)
        e = _send(result.edges, "writeToFile:atomically:")
        assert e.dst == "objc:NSData:0-0:writeToFile.atomically.:unresolved", e.dst
        cat = [s for s in result.symbols if s.kind == "class" and s.name == "NSData"]
        assert cat and (cat[0].meta or {}).get("category") == "Extras"

    def test_declared_project_class_with_a_category_stays_hint_only(self, tmp_path: Path) -> None:
        _check_grammar_or_skip(is_objc_tree_sitter_available, "objc")
        root = tmp_path / "pc"
        root.mkdir()
        (root / "Svc.m").write_text(
            "@interface Svc : NSObject\n@end\n@implementation Svc\n@end\n"
            "@implementation Svc (Extras)\n@end\n"
        )
        (root / "Main.m").write_text(WRAP % (
            "- (void)run:(Svc *)s {\n"
            "    [s frob];\n"
            "}"
        ))
        e = _send(analyze_objc(root).edges, "frob")
        assert e.dst == "objc:external:0-0:frob:unresolved", e.dst
        assert (e.meta or {}).get("receiver_type_hint") == "Svc"


class TestAClassMessageToAProjectClassIsHintOnly:
    """The class-MESSAGE arm takes the same ``project_classes`` guard as the
    declared arm (WI-dason, WI-higob).

    ``Svc`` in the module slot for ``[Svc alloc]`` would assert an external
    module that does not exist. A project class is a symbol, not a module, so
    it rides in a call fact only: ``qualifier`` for a class message (ADR-0064,
    batch 5d: the call site names the class; it was ``receiver_type_hint``),
    ``receiver_type_hint`` for a declared ``(Svc *)s`` receiver as above.
    """

    def _project(self, root: Path, body: str) -> list[Edge]:
        _check_grammar_or_skip(is_objc_tree_sitter_available, "objc")
        root.mkdir(parents=True)
        (root / "Svc.m").write_text(
            "@interface Svc : NSObject\n+ (void)log:(NSString *)m;\n@end\n"
            "@implementation Svc\n+ (void)log:(NSString *)m { }\n@end\n"
        )
        (root / "Main.m").write_text(WRAP % body)
        return analyze_objc(root).edges

    def test_a_class_message_to_a_project_class(self, tmp_path: Path) -> None:
        edges = self._project(tmp_path / "a", "- (void)run {\n    [Svc alloc];\n}")
        e = _send(edges, "alloc")
        assert e.dst == "objc:external:0-0:alloc:unresolved", e.dst
        assert e.dst_ref is None
        assert (e.meta or {}).get("qualifier") == "Svc"
        assert "receiver_type_hint" not in (e.meta or {})
        assert (e.meta or {}).get("call_construct") == "method"

    def test_a_project_class_method_of_another_file_is_reported(self, tmp_path: Path) -> None:
        """``+[Svc log:]`` exists in another file, so the send reaches the
        unresolved arm -- the shape of a logging call such as ``[DDLog
        log:...]``. The analyzer binds only a class method of the caller's
        own file (ADR-0064, batch 5d)."""
        edges = self._project(tmp_path / "b", "- (void)run {\n    [Svc log:@\"x\"];\n}")
        e = _send(edges, "log:")
        assert e.dst == "objc:external:0-0:log.:unresolved", e.dst
        assert e.dst_ref is None
        assert (e.meta or {}).get("qualifier") == "Svc"

    def test_a_class_message_to_the_callers_own_class_names_it(
        self, tmp_path: Path,
    ) -> None:
        """``[Main make]`` inside Main, with no ``+make`` in the file, names
        Main as any class message names its class (``qualifier``; ADR-0064,
        batch 5d) -- never the module slot. It carried ``enclosing_class``,
        which sent it to the caller's chain the way a ``self`` send goes, with
        no word that the class side was meant."""
        edges = self._project(tmp_path / "own", "- (void)run {\n    [Main make];\n}")
        e = _send(edges, "make")
        assert e.dst == "objc:external:0-0:make:unresolved", e.dst
        assert e.dst_ref is None
        assert "receiver_type_hint" not in (e.meta or {})
        assert "enclosing_class" not in (e.meta or {})
        assert (e.meta or {}).get("qualifier") == "Main"

    def test_CONTROL_a_framework_class_message_keeps_the_slot(self, tmp_path: Path) -> None:
        edges = self._project(tmp_path / "c", (
            "- (void)run {\n    [NSFileManager defaultManager];\n}"
        ))
        e = _send(edges, "defaultManager")
        assert e.dst == "objc:NSFileManager:0-0:defaultManager:unresolved", e.dst
        assert e.dst_ref is not None and e.dst_ref.module_path == "NSFileManager"

    def test_CONTROL_a_category_does_not_make_the_class_messaged_first_party(
        self, tmp_path: Path,
    ) -> None:
        _check_grammar_or_skip(is_objc_tree_sitter_available, "objc")
        root = tmp_path / "d"
        root.mkdir()
        (root / "NSFileManager+X.m").write_text(
            "@implementation NSFileManager (X)\n- (void)x_go { }\n@end\n"
        )
        (root / "Main.m").write_text(WRAP % (
            "- (void)run {\n    [NSFileManager defaultManager];\n}"
        ))
        e = _send(analyze_objc(root).edges, "defaultManager")
        assert e.dst == "objc:NSFileManager:0-0:defaultManager:unresolved", e.dst


class TestANonClassTypeSpellingIsNotADeclaredClass:
    """``__auto_type`` parses as a ``type_identifier``, and read as a class it
    would name a module that cannot exist (WI-dason). It is a type-inference
    KEYWORD, so the declaration is
    read the way ``id x = [obj sel]`` is: the registry's answer for the
    initialiser, else untyped. ``instancetype`` is the same family."""

    def test_auto_type_takes_the_initialisers_registered_class(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "a", WRAP % (
            "- (void)run {\n"
            "    __auto_type fm = [NSFileManager defaultManager];\n"
            "    [fm fileExistsAtPath:@\"/tmp/x\"];\n"
            "}"
        ))
        e = _send(edges, "fileExistsAtPath:")
        assert e.dst == "objc:NSFileManager:0-0:fileExistsAtPath.:unresolved", e.dst
        assert (e.meta or {}).get("receiver_type_hint") == "NSFileManager"
        assert tag_io_boundaries(edges, {"objc": load_catalog("objc")}) >= 1

    def test_auto_type_with_an_unregistered_initialiser_stays_untyped(
        self, tmp_path: Path,
    ) -> None:
        edges = _edges(tmp_path / "b", WRAP % (
            "- (void)run {\n"
            "    __auto_type q = [self make];\n"
            "    [q frob];\n"
            "}"
        ))
        e = _send(edges, "frob")
        assert e.dst == "objc:external:0-0:frob:unresolved", e.dst
        assert "receiver_type_hint" not in (e.meta or {})

    def test_an_instancetype_parameter_is_not_a_class(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "c", WRAP % (
            "- (void)take:(instancetype)b {\n"
            "    [b frob];\n"
            "}"
        ))
        e = _send(edges, "frob")
        assert e.dst == "objc:external:0-0:frob:unresolved", e.dst
        assert "receiver_type_hint" not in (e.meta or {})


class TestANullabilityQualifierIsSkippedForTheClassAfterIt:
    """The grammar does not know ``nonnull`` (nor ``null_unspecified`` /
    ``null_resettable``) and parses it as a ``type_identifier`` AHEAD of the
    class, so taking the first ``type_identifier`` would name ``nonnull`` as
    the class (WI-dason). ``nullable`` parses as a ``type_qualifier`` and never
    reaches this path."""

    def test_a_nonnull_parameter_carries_the_class_after_it(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "a", WRAP % (
            "- (BOOL)check:(nonnull NSFileManager *)fm {\n"
            "    return [fm fileExistsAtPath:@\"/tmp/x\"];\n"
            "}"
        ))
        e = _send(edges, "fileExistsAtPath:")
        assert e.dst == "objc:NSFileManager:0-0:fileExistsAtPath.:unresolved", e.dst
        assert tag_io_boundaries(edges, {"objc": load_catalog("objc")}) >= 1

    def test_null_unspecified_and_null_resettable_are_skipped_too(self, tmp_path: Path) -> None:
        edges = _edges(tmp_path / "b", WRAP % (
            "- (void)a:(null_unspecified NSString *)p b:(null_resettable NSData *)q {\n"
            "    [p frobP];\n"
            "    [q frobQ];\n"
            "}"
        ))
        assert _send(edges, "frobP").dst == "objc:NSString:0-0:frobP:unresolved"
        assert _send(edges, "frobQ").dst == "objc:NSData:0-0:frobQ:unresolved"

    def test_a_nonnull_id_parameter_stays_untyped(self, tmp_path: Path) -> None:
        """``(nonnull id<NSCopying>)`` -- the protocol name is not a class, and
        skipping the qualifier must not reach into the protocol list."""
        edges = _edges(tmp_path / "c", WRAP % (
            "- (void)take:(nonnull id<NSCopying>)c {\n"
            "    [c frob];\n"
            "}"
        ))
        e = _send(edges, "frob")
        assert e.dst == "objc:external:0-0:frob:unresolved", e.dst
        assert "receiver_type_hint" not in (e.meta or {})


def test_first_descendant_returns_none_when_the_kind_is_absent() -> None:
    """``_first_descendant`` answers ``None``, not a wrong node, when no
    descendant has the asked-for kind -- the fallback the declared-receiver
    reader (``_objc_declared_receiver_types``) relies on when a declarator
    holds no identifier."""
    import tree_sitter
    import tree_sitter_objc

    from hypergumbo_lang_mainstream.objc import _first_descendant

    parser = tree_sitter.Parser(tree_sitter.Language(tree_sitter_objc.language()))
    root = parser.parse(b"int x;\n").root_node
    assert _first_descendant(root, "identifier") is not None  # reach: the walk finds real kinds
    assert _first_descendant(root, "no_such_node_kind") is None
