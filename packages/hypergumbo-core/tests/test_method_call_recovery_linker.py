# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the method-call-recovery linker (history: WI-gigoz).

When a caller has both:
  - a `calls`/`instantiates` edge to a Class node, and
  - a sibling `calls`-to-unresolved edge whose bare name matches a method
    contained in that Class,
the linker emits a synthetic `calls -> Class.method` edge so that forward
slice can traverse from the caller to the actual method without fanning out
through every sibling method on the class (which the slice intentionally
suppresses; see test_forward_slice_class_reaches_method_then_no_sibling_explosion).
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core import resolved_by
from hypergumbo_core.ir import Edge, ExternalRef, Span, Symbol
from hypergumbo_core.linkers.method_call_recovery import (
    _parse_unresolved_name,
    _short_name,
    link_method_call_recovery,
)
from hypergumbo_core.linkers.registry import LinkerContext


def _sym(
    sid: str,
    name: str,
    kind: str,
    language: str = "kotlin",
    path: str = "App.kt",
    start: int = 1,
    end: int = 5,
) -> Symbol:
    return Symbol(
        id=sid,
        name=name,
        kind=kind,
        language=language,
        path=path,
        span=Span(start_line=start, end_line=end, start_col=0, end_col=0),
        origin="test",
        origin_run_id="test-run",
        meta=None,
    )


def _edge(src: str, dst: str, edge_type: str, line: int = 10,
          evidence_type: str = "ast_call_direct") -> Edge:
    return Edge.create(
        src=src,
        dst=dst,
        edge_type=edge_type,
        line=line,
        origin="test",
        evidence_type=evidence_type,

        origin_run_id="test",
    )


def _ctx(symbols: list[Symbol], edges: list[Edge]) -> LinkerContext:
    return LinkerContext(repo_root=Path("/test"), symbols=symbols, edges=edges)


class TestMethodCallRecovery:
    """Recovery for chained calls like ``CliRunner().run(args)``."""

    def test_recovers_method_call_from_unresolved_sibling(self) -> None:
        """The canonical case: ``CliRunner().run(args)``."""
        main = _sym("k:App.kt:5-9:main:function", "main", "function", start=5, end=9)
        cls = _sym("k:CliRunner.kt:1-30:CliRunner:class", "CliRunner", "class",
                   path="CliRunner.kt", start=1, end=30)
        run_method = _sym("k:CliRunner.kt:10-20:CliRunner.run:method",
                          "CliRunner.run", "method", path="CliRunner.kt",
                          start=10, end=20)

        edges = [
            # Constructor invocation lands on the class.
            _edge(main.id, cls.id, "calls", line=7),
            # Containment from class -> method (provided by containment linker).
            _edge(cls.id, run_method.id, "contains", line=10),
            # Sibling unresolved-call edge with the bare method name in dst.
            _edge(main.id, "kotlin:external:0-0:run:unresolved",
                  "calls", line=7, evidence_type="ast_method_unresolved"),
        ]

        result = link_method_call_recovery(_ctx([main, cls, run_method], edges))

        assert len(result.edges) == 1
        new_edge = result.edges[0]
        assert new_edge.src == main.id
        assert new_edge.dst == run_method.id
        assert new_edge.edge_type == "calls"
        assert new_edge.evidence_type == "ast_call"
        assert new_edge.meta.get("call_construct") == "method"
        assert new_edge.meta.get("resolution_quality") == "recovery"
        assert new_edge.resolved_by == resolved_by.CLASS_HINT

    def test_no_recovery_when_method_not_in_class(self) -> None:
        """If the unresolved name is not contained in the called class, skip."""
        main = _sym("py:m.py:1-5:main:function", "main", "function", language="python")
        cls = _sym("py:m.py:10-20:Foo:class", "Foo", "class", language="python")
        # Foo contains 'bar', not 'baz'.
        bar = _sym("py:m.py:11-15:Foo.bar:method", "Foo.bar", "method",
                   language="python", start=11, end=15)
        edges = [
            _edge(main.id, cls.id, "calls", line=2),
            _edge(cls.id, bar.id, "contains", line=11),
            _edge(main.id, "python:external:0-0:baz:unresolved", "calls", line=2),
        ]
        result = link_method_call_recovery(_ctx([main, cls, bar], edges))
        assert result.edges == []

    def test_no_recovery_without_unresolved_sibling(self) -> None:
        """A bare ``calls -> Class`` with no unresolved sibling is left alone."""
        main = _sym("py:m.py:1-5:main:function", "main", "function", language="python")
        cls = _sym("py:m.py:10-20:Foo:class", "Foo", "class", language="python")
        bar = _sym("py:m.py:11-15:Foo.bar:method", "Foo.bar", "method",
                   language="python")
        edges = [
            _edge(main.id, cls.id, "calls", line=2),
            _edge(cls.id, bar.id, "contains", line=11),
        ]
        result = link_method_call_recovery(_ctx([main, cls, bar], edges))
        assert result.edges == []

    def test_disambiguation_by_membership(self) -> None:
        """When two classes are called and only one contains the method,
        the linker picks the matching class even if the other is closer."""
        main = _sym("j:M.java:1-10:main:method", "main", "method", language="java",
                    path="M.java")
        # ClassA has no 'launch' method
        cls_a = _sym("j:A.java:1-10:A:class", "A", "class", language="java",
                     path="A.java")
        # ClassB contains 'launch'
        cls_b = _sym("j:B.java:1-30:B:class", "B", "class", language="java",
                     path="B.java")
        launch = _sym("j:B.java:5-10:B.launch:method", "B.launch", "method",
                      language="java", path="B.java", start=5, end=10)
        edges = [
            _edge(main.id, cls_a.id, "calls", line=3),  # closer
            _edge(main.id, cls_b.id, "calls", line=8),  # farther
            _edge(cls_b.id, launch.id, "contains", line=5),
            _edge(main.id, "java:external:0-0:launch:unresolved", "calls", line=4),
        ]
        result = link_method_call_recovery(_ctx([main, cls_a, cls_b, launch], edges))
        assert len(result.edges) == 1
        assert result.edges[0].dst == launch.id

    def test_line_proximity_tiebreaker(self) -> None:
        """When multiple candidate classes contain the method, pick the
        class whose call edge is closest in line number to the unresolved
        edge."""
        main = _sym("py:m.py:1-30:main:function", "main", "function",
                    language="python")
        cls_far = _sym("py:m.py:1-10:Far:class", "Far", "class",
                       language="python", path="far.py")
        cls_near = _sym("py:m.py:1-10:Near:class", "Near", "class",
                        language="python", path="near.py")
        method_far = _sym("py:far.py:5-9:Far.run:method", "Far.run", "method",
                          language="python", path="far.py", start=5, end=9)
        method_near = _sym("py:near.py:5-9:Near.run:method", "Near.run", "method",
                           language="python", path="near.py", start=5, end=9)
        edges = [
            _edge(main.id, cls_far.id, "calls", line=2),
            _edge(main.id, cls_near.id, "calls", line=15),
            _edge(cls_far.id, method_far.id, "contains", line=5),
            _edge(cls_near.id, method_near.id, "contains", line=5),
            _edge(main.id, "python:external:0-0:run:unresolved", "calls", line=16),
        ]
        result = link_method_call_recovery(_ctx(
            [main, cls_far, cls_near, method_far, method_near], edges,
        ))
        assert len(result.edges) == 1
        assert result.edges[0].dst == method_near.id

    def test_instantiates_edge_also_triggers_recovery(self) -> None:
        """The class hint can come from an ``instantiates`` edge (e.g. JS/TS
        ``new Foo()``) just as well as from a fallback ``calls`` edge."""
        main = _sym("ts:m.ts:1-5:main:function", "main", "function",
                    language="typescript", path="m.ts")
        cls = _sym("ts:F.ts:1-30:Foo:class", "Foo", "class",
                   language="typescript", path="F.ts")
        bark = _sym("ts:F.ts:10-15:Foo.bark:method", "Foo.bark", "method",
                    language="typescript", path="F.ts", start=10, end=15)
        edges = [
            _edge(main.id, cls.id, "instantiates", line=2),
            _edge(cls.id, bark.id, "contains", line=10),
            _edge(main.id, "typescript:external:0-0:bark:unresolved",
                  "calls", line=2),
        ]
        result = link_method_call_recovery(_ctx([main, cls, bark], edges))
        assert len(result.edges) == 1
        assert result.edges[0].dst == bark.id

    def test_does_not_duplicate_existing_resolved_edge(self) -> None:
        """If the caller already has a direct ``calls`` edge to the method,
        the linker does not emit a duplicate."""
        main = _sym("py:m.py:1-5:main:function", "main", "function",
                    language="python")
        cls = _sym("py:m.py:10-20:Foo:class", "Foo", "class", language="python")
        bar = _sym("py:m.py:11-15:Foo.bar:method", "Foo.bar", "method",
                   language="python")
        edges = [
            _edge(main.id, cls.id, "calls", line=2),
            _edge(cls.id, bar.id, "contains", line=11),
            _edge(main.id, bar.id, "calls", line=2),  # already resolved
            _edge(main.id, "python:external:0-0:bar:unresolved", "calls", line=2),
        ]
        result = link_method_call_recovery(_ctx([main, cls, bar], edges))
        assert result.edges == []

    def test_contains_edge_from_non_class_is_ignored(self) -> None:
        """A ``contains`` edge whose src is not a class symbol is ignored
        (e.g., module->function) — only class-owned methods are eligible."""
        main = _sym("py:m.py:1-5:main:function", "main", "function",
                    language="python")
        cls = _sym("py:m.py:10-20:Foo:class", "Foo", "class", language="python")
        bar = _sym("py:m.py:11-15:Foo.bar:method", "Foo.bar", "method",
                   language="python")
        # A non-class container also "contains" something with name "bar"
        module = _sym("py:m.py:1-100:m:module", "m", "module", language="python")
        bystander = _sym("py:m.py:50-60:bar:function", "bar", "function",
                         language="python")
        edges = [
            _edge(main.id, cls.id, "calls", line=2),
            _edge(cls.id, bar.id, "contains", line=11),
            # Non-class containment that should be ignored:
            _edge(module.id, bystander.id, "contains", line=50),
            _edge(main.id, "python:external:0-0:bar:unresolved", "calls", line=2),
        ]
        result = link_method_call_recovery(_ctx(
            [main, cls, bar, module, bystander], edges,
        ))
        assert len(result.edges) == 1
        assert result.edges[0].dst == bar.id

    def test_contains_edge_with_dangling_dst_is_ignored(self) -> None:
        """A ``contains`` edge whose dst symbol id is not in the symbol set
        is silently skipped (defensive against malformed graphs)."""
        main = _sym("py:m.py:1-5:main:function", "main", "function",
                    language="python")
        cls = _sym("py:m.py:10-20:Foo:class", "Foo", "class", language="python")
        edges = [
            _edge(main.id, cls.id, "calls", line=2),
            # contains-edge dst points at a symbol that does not exist
            _edge(cls.id, "py:missing:0-0:Foo.ghost:method", "contains", line=11),
            _edge(main.id, "python:external:0-0:ghost:unresolved", "calls", line=2),
        ]
        result = link_method_call_recovery(_ctx([main, cls], edges))
        assert result.edges == []

    def test_unresolved_dst_with_unparseable_format_is_skipped(self) -> None:
        """An unresolved dst that doesn't fit the bare-name pattern is
        ignored without crashing."""
        main = _sym("py:m.py:1-5:main:function", "main", "function",
                    language="python")
        cls = _sym("py:m.py:10-20:Foo:class", "Foo", "class", language="python")
        bar = _sym("py:m.py:11-15:Foo.bar:method", "Foo.bar", "method",
                   language="python")
        edges = [
            _edge(main.id, cls.id, "calls", line=2),
            _edge(cls.id, bar.id, "contains", line=11),
            # malformed unresolved dst (only 2 parts before :unresolved suffix)
            _edge(main.id, "garbled:unresolved", "calls", line=2),
        ]
        result = link_method_call_recovery(_ctx([main, cls, bar], edges))
        assert result.edges == []


class TestHelpers:
    """Direct unit tests for the small helpers."""

    def test_short_name_no_separator(self) -> None:
        assert _short_name("bare") == "bare"

    def test_short_name_dot_separator(self) -> None:
        assert _short_name("Foo.bar") == "bar"

    def test_short_name_double_colon(self) -> None:
        assert _short_name("Foo::bar") == "bar"

    def test_short_name_hash(self) -> None:
        assert _short_name("Foo#bar") == "bar"

    def test_parse_unresolved_name_happy_path(self) -> None:
        assert _parse_unresolved_name(
            "kotlin:external:0-0:run:unresolved",
        ) == "run"

    def test_parse_unresolved_name_missing_suffix(self) -> None:
        assert _parse_unresolved_name("kotlin:external:0-0:run") is None

    def test_parse_unresolved_name_too_few_parts(self) -> None:
        assert _parse_unresolved_name("garbled:unresolved") is None


# ---------------------------------------------------------------------------
# INV-zuhub property tests: method_call_recovery fallback (WI-ruzin)
# ---------------------------------------------------------------------------


class TestInvZuhubMethodCallRecoveryFallback:
    """INV-zuhub item 1, calls family — method_call_recovery line-proximity pick.

    When more than one class hint each contains a method matching the
    unresolved name, the line-proximity tiebreaker is a heuristic — the
    chosen method may not be the runtime dispatch target. Such
    resolutions are simple-name fallbacks per INV-zuhub.
    """

    def test_single_class_hint_keeps_high_confidence(self) -> None:
        main = _sym(
            "k:App.kt:5-9:main:function", "main", "function", start=5, end=9,
        )
        cls = _sym(
            "k:CliRunner.kt:1-30:CliRunner:class", "CliRunner", "class",
            path="CliRunner.kt", start=1, end=30,
        )
        run_method = _sym(
            "k:CliRunner.kt:10-20:CliRunner.run:method",
            "CliRunner.run", "method", path="CliRunner.kt",
            start=10, end=20,
        )
        edges = [
            _edge(main.id, cls.id, "calls", line=7),
            _edge(cls.id, run_method.id, "contains", line=10),
            _edge(main.id, "kotlin:external:0-0:run:unresolved",
                  "calls", line=7, evidence_type="ast_method_unresolved"),
        ]
        result = link_method_call_recovery(_ctx([main, cls, run_method], edges))
        assert len(result.edges) == 1
        edge = result.edges[0]
        assert (edge.meta or {}).get("disambiguation_fallback") is not True
        # base confidence preserved
        assert edge.confidence > 0.5

    def test_multiple_class_hints_resolve_as_fallback(self) -> None:
        """Two class hints (e.g. ``Foo()`` and ``Bar()`` both have a
        ``run`` method) — the line-proximity pick is heuristic and the
        edge downgrades to ``confidence <= 0.5`` + fallback flag.
        """
        main = _sym(
            "k:App.kt:5-9:main:function", "main", "function", start=5, end=9,
        )
        cls_a = _sym(
            "k:FooRunner.kt:1-30:FooRunner:class", "FooRunner", "class",
            path="FooRunner.kt", start=1, end=30,
        )
        cls_b = _sym(
            "k:BarRunner.kt:1-30:BarRunner:class", "BarRunner", "class",
            path="BarRunner.kt", start=1, end=30,
        )
        run_a = _sym(
            "k:FooRunner.kt:10-20:FooRunner.run:method",
            "FooRunner.run", "method", path="FooRunner.kt",
            start=10, end=20,
        )
        run_b = _sym(
            "k:BarRunner.kt:10-20:BarRunner.run:method",
            "BarRunner.run", "method", path="BarRunner.kt",
            start=10, end=20,
        )
        edges = [
            # Two class hints from the same caller.
            _edge(main.id, cls_a.id, "calls", line=6),
            _edge(main.id, cls_b.id, "calls", line=8),
            _edge(cls_a.id, run_a.id, "contains", line=10),
            _edge(cls_b.id, run_b.id, "contains", line=10),
            _edge(main.id, "kotlin:external:0-0:run:unresolved",
                  "calls", line=7, evidence_type="ast_method_unresolved"),
        ]
        result = link_method_call_recovery(
            _ctx([main, cls_a, cls_b, run_a, run_b], edges),
        )
        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.dst in {run_a.id, run_b.id}
        assert edge.confidence <= 0.5
        assert edge.meta is not None
        assert edge.meta.get("disambiguation_fallback") is True
        assert edge.meta.get("resolution_quality") == "recovery"


# ---------------------------------------------------------------------------
# short_name and parse_unresolved_name are public so other linkers can share
# the qualified-name short-form and unresolved-dst parsing helpers without
# re-implementing them (inherited_calls imports short_name;
# receiver_type_dispatch and single_holder_name import both).
# _short_name and _parse_unresolved_name are private aliases of the same
# functions. (history: WI-gifar)
# ---------------------------------------------------------------------------


class TestShortNamePublic:
    """The public short_name and its private alias are one function."""

    def test_public_name_is_importable(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import short_name
        assert callable(short_name)

    def test_dot_separator(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import short_name
        assert short_name("com.example.UserService.findUser") == "findUser"

    def test_hash_separator_ruby_style(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import short_name
        assert short_name("UserController#index") == "index"

    def test_double_colon_separator(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import short_name
        assert short_name("std::vector::push_back") == "push_back"

    def test_no_separator_returns_input(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import short_name
        assert short_name("bareName") == "bareName"

    def test_public_and_private_names_share_implementation(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import (
            _short_name,
            short_name,
        )
        assert short_name is _short_name


class TestParseUnresolvedNamePublic:
    """The public parse_unresolved_name and its private alias are one function."""

    def test_public_name_is_importable(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import parse_unresolved_name
        assert callable(parse_unresolved_name)

    def test_extracts_name_from_standard_dst(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import parse_unresolved_name
        assert parse_unresolved_name(
            "kotlin:external:0-0:run:unresolved"
        ) == "run"

    def test_returns_none_for_non_unresolved_dst(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import parse_unresolved_name
        assert parse_unresolved_name("sym:CliRunner.run") is None

    def test_returns_none_for_too_few_parts(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import parse_unresolved_name
        assert parse_unresolved_name("foo:unresolved") is None

    def test_public_and_private_names_share_implementation(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import (
            _parse_unresolved_name,
            parse_unresolved_name,
        )
        assert parse_unresolved_name is _parse_unresolved_name


class TestTheHintMustNotContradictTheDeclaredReceiver:
    """A class hint that DISAGREES with the edge's own ``receiver_type_hint``
    is evidence against the recovery, not permission to guess (INV-nakut-guard).

    The failure it refuses (Java, where the linker sees variable-receiver calls
    by their bare method name):

        float d = audio.getSamples().length / (float) audio.getSampleRate();

    ``audio`` is a ``GeneratedAudio``; the enclosing ``main`` also instantiates
    ``OfflineTts``; several classes declare ``getSampleRate``; and the
    line-proximity tiebreaker would choose ``OfflineTts``. The edge itself
    carries ``receiver_type_hint="GeneratedAudio"`` — the evidence to refuse.

    THE GUARD IS ONLY AS WIDE AS THE EVIDENCE. An edge with no stamp is
    unchanged: that is the shape this linker was built for
    (``CliRunner().run()`` has no receiver variable to declare a type for), and
    every language that stamps no receiver type is unaffected. (history: WI-nakut)
    """

    @staticmethod
    def _fixture(declared: str | None) -> tuple[list[Symbol], list[Edge]]:
        """``main`` instantiates ``Tts`` and calls ``m()`` on something else.

        Both classes declare ``m``; only ``Tts`` is a class hint.
        """
        main = _sym("k:App.kt:5-9:main:function", "main", "function",
                    start=5, end=9)
        tts = _sym("k:Tts.kt:1-30:Tts:class", "Tts", "class", path="Tts.kt",
                   start=1, end=30)
        tts_m = _sym("k:Tts.kt:10-20:Tts.m:method", "Tts.m", "method",
                     path="Tts.kt", start=10, end=20)
        audio = _sym("k:Audio.kt:1-30:Audio:class", "Audio", "class",
                     path="Audio.kt", start=1, end=30)
        audio_m = _sym("k:Audio.kt:10-20:Audio.m:method", "Audio.m", "method",
                       path="Audio.kt", start=10, end=20)
        meta = {"call_construct": "method"}
        if declared is not None:
            meta["receiver_type_hint"] = declared
        call = Edge.create(
            src=main.id, dst="kotlin:external:0-0:m:unresolved",
            edge_type="calls", line=7, origin="test",
            evidence_type="ast_method_unresolved", origin_run_id="test",
            meta=meta,
        )
        edges = [
            _edge(main.id, tts.id, "calls", line=7),
            _edge(tts.id, tts_m.id, "contains", line=10),
            _edge(audio.id, audio_m.id, "contains", line=10),
            call,
        ]
        return [main, tts, tts_m, audio, audio_m], edges

    def test_a_contradicting_hint_recovers_nothing(self) -> None:
        """The failure shape: the receiver is declared ``Audio`` and the
        only class hint is ``Tts``."""
        symbols, edges = self._fixture("Audio")
        result = link_method_call_recovery(_ctx(symbols, edges))
        assert result.edges == [], [e.dst for e in result.edges]

    def test_an_agreeing_hint_still_recovers(self) -> None:
        """CONTROL, and the common case: ``wi.leave()``
        where ``wi`` is declared ``WaitingItem`` and ``WaitingItem`` is the
        hint. The guard must cost these nothing."""
        symbols, edges = self._fixture("Tts")
        result = link_method_call_recovery(_ctx(symbols, edges))
        assert [e.dst for e in result.edges] == ["k:Tts.kt:10-20:Tts.m:method"]

    def test_an_unstamped_edge_is_unchanged(self) -> None:
        """CONTROL: the WI-gigoz shape this linker exists for, and every
        language that stamps no receiver type."""
        symbols, edges = self._fixture(None)
        result = link_method_call_recovery(_ctx(symbols, edges))
        assert [e.dst for e in result.edges] == ["k:Tts.kt:10-20:Tts.m:method"]

    def test_the_declared_type_is_compared_on_its_SHORT_name(self) -> None:
        """A stamped type may be qualified (``java.io.File``) while a class
        symbol's name is its short form, so the comparison is short-to-short.
        Asserted rather than assumed: comparing the qualified spelling against
        a short class name refuses EVERY recovery, which would read as "the
        guard works" while actually disabling the linker."""
        symbols, edges = self._fixture("com.example.Tts")
        result = link_method_call_recovery(_ctx(symbols, edges))
        assert [e.dst for e in result.edges] == ["k:Tts.kt:10-20:Tts.m:method"]

    def test_the_declared_type_is_compared_without_its_type_arguments(self) -> None:
        """A hint keeps the type arguments the source wrote (``Tts<Int>``,
        ``a.b.Tts<c.Voice>``); the class symbol is named ``Tts``. Read whole,
        the last dotted segment of the second is ``Voice>`` and every generic
        receiver would contradict its own class."""
        for declared in ("Tts<Int>", "a.b.Tts<c.Voice>"):
            symbols, edges = self._fixture(declared)
            result = link_method_call_recovery(_ctx(symbols, edges))
            assert [e.dst for e in result.edges] == ["k:Tts.kt:10-20:Tts.m:method"], declared
        symbols, edges = self._fixture("Audio<Tts>")
        assert link_method_call_recovery(_ctx(symbols, edges)).edges == []


class TestAProducerThatNamedTheModuleIsNotOverridden:
    """WI-rulik: a COMPLETE external identity key refuses the recovery.

    This linker resolves by class-hint-and-short-name with a line-proximity
    tiebreaker and NO receiver evidence. When the producer already stated
    WHERE the callee lives — ``dst_ref`` with a module path, the complete
    external identity key of ADR-0035 / ADR-0057 §15.1 — it made a positive
    claim from strictly more evidence than a name match, and this linker has
    nothing to refute it with.

    Overriding such a claim yields edges like
    ``tree_sitter.Language(tree_sitter_rust.language())`` bound to
    ``Symbol.language``, ``id(stub)`` to ``Symbol.id``, ``type(e).__name__``
    to ``IpcPattern.type``. It is the same rule ADR-0057 §11 applies to a
    merge and §14 to a supersession, applied here at the producer instead:
    an in-repo answer CONTRADICTS a stated module rather than filling it.
    An ``ExternalRef`` with an EMPTY module path states nothing and does not
    refuse — ``ir.stated_module_of`` is the one reader of that distinction.
    """

    @staticmethod
    def _graph() -> tuple[list[Symbol], list[Edge], Edge]:
        main = _sym("py:m.py:1-5:main:function", "main", "function", language="python")
        cls = _sym("py:m.py:10-20:Symbol:class", "Symbol", "class", language="python")
        member = _sym("py:m.py:11-15:Symbol.language:method",
                      "Symbol.language", "method", language="python", start=11, end=15)
        ucall = _edge(main.id, "python:external:0-0:language:unresolved", "calls", line=2)
        edges = [
            _edge(main.id, cls.id, "calls", line=2),
            _edge(cls.id, member.id, "contains", line=11),
            ucall,
        ]
        return [main, cls, member], edges, ucall

    def test_an_abstaining_stub_is_still_recovered(self) -> None:
        symbols, edges, ucall = self._graph()
        assert ucall.dst_ref is None
        assert len(link_method_call_recovery(_ctx(symbols, edges)).edges) == 1

    def test_an_empty_module_path_states_nothing_and_is_still_recovered(self) -> None:
        symbols, edges, ucall = self._graph()
        ucall.dst_ref = ExternalRef(lang="python", module_path="", name="language")
        assert len(link_method_call_recovery(_ctx(symbols, edges)).edges) == 1

    def test_a_stated_module_refuses_the_recovery(self) -> None:
        symbols, edges, ucall = self._graph()
        ucall.dst_ref = ExternalRef(
            lang="python", module_path="tree_sitter_rust", name="language",
        )
        assert link_method_call_recovery(_ctx(symbols, edges)).edges == []

    def test_the_refusal_is_per_call_not_per_site(self) -> None:
        """Two calls on one line, one stating a module and one abstaining:
        ``a.b(c.d())``. The refusal reads the unresolved edge this recovery
        was derived FROM, so the sibling's claim neither refuses it nor is
        refused by it."""
        symbols, edges, ucall = self._graph()
        ucall.dst_ref = ExternalRef(
            lang="python", module_path="tree_sitter_rust", name="language",
        )
        other_member = _sym("py:m.py:16-18:Symbol.wrap:method",
                            "Symbol.wrap", "method", language="python", start=16, end=18)
        sibling = _edge(symbols[0].id, "python:external:0-0:wrap:unresolved",
                        "calls", line=2)
        symbols.append(other_member)
        edges.append(_edge(symbols[1].id, other_member.id, "contains", line=16))
        edges.append(sibling)
        recovered = link_method_call_recovery(_ctx(symbols, edges)).edges
        assert [e.dst for e in recovered] == [other_member.id]


# ── A declared non-callable is evidence AGAINST a binding (WI-fihun) ──
#
# Without this gate the linker binds `calls` edges to FIELDS:
# ``m.start()`` / ``m.end()`` on a ``re.Match`` become ``ItemIdMatch.start`` /
# ``ItemIdMatch.end``, both declared ``int``. An int instance is not callable,
# so the binding is outside this linker's own premise — it stamps
# ``call_construct="method"``.
#
# A BLANKET ``kind == "field"`` REFUSAL IS NOT SAFE, which is why the gate reads
# the declared type instead: a JS/TS class property and a Python dataclass field
# can both hold a callable, and ``js_ts.py`` records ``property_signature``
# members as ``field``. The safe polarity is a POSITIVE refusal — refuse when
# the declared type is PRESENT and every arm of it names a non-callable value
# type, never when it is absent or when any arm is something we cannot vouch for.
#
# READING ``Symbol.signature``'S VALUE IS GRANDFATHERED. Its ``# axis:
# callable-signature`` declaration (ADR-0058, ``hypergumbo_core.signature_axis``)
# lists this gate among the consumers allowed to parse the value (history:
# INV-lotoh). It is also the ONLY place a Python field's declared type is
# recorded: field symbols carry no declared-type meta key.


def _typed_sym(
    sid: str, name: str, kind: str, signature: str | None,
    *, path: str = "app.py", start: int = 1, end: int = 5,
) -> Symbol:
    sym = _sym(sid, name, kind, language="python", path=path, start=start, end=end)
    sym.signature = signature
    return sym


def _one_candidate_ctx(member: Symbol) -> LinkerContext:
    """A caller with one class hint and one unresolved call matching `member`.

    The minimal shape this linker acts on: ``caller`` instantiates ``Holder``,
    and has a sibling unresolved call whose bare name is the member's name.
    """
    caller = _typed_sym("py:caller", "caller", "function", None, start=20, end=30)
    holder = _typed_sym("py:Holder", "Holder", "class", None, start=1, end=10)
    symbols = [caller, holder, member]
    edges = [
        _edge(caller.id, holder.id, "instantiates", line=21),
        _edge(holder.id, member.id, "contains", line=3),
        _edge(
            caller.id,
            f"python:external:0-0:{member.name}:unresolved",
            "calls",
            line=22,
        ),
    ]
    return _ctx(symbols, edges)


class TestDeclaredNonCallableTargetIsRefused:
    """WI-fihun: field mis-bindings the gate refuses, and the arms that must survive."""

    def test_an_int_declared_member_is_not_a_call_target(self) -> None:
        """The core case: ``m.start()`` -> ``ItemIdMatch.start: int``."""
        member = _typed_sym("py:Holder.start", "start", "field", "int")
        recovered = link_method_call_recovery(_one_candidate_ctx(member)).edges
        assert recovered == [], (
            "the linker bound a `calls` edge to a member declared `int`; an int "
            "instance is not callable, so this is outside its own premise"
        )

    def test_a_method_target_is_still_recovered(self) -> None:
        """DIFFERENCE arm (L17). Without it, an always-refuse gate would pass."""
        member = _typed_sym(
            "py:Holder.start", "start", "method", "(self) -> int",
        )
        recovered = link_method_call_recovery(_one_candidate_ctx(member)).edges
        assert [e.dst for e in recovered] == [member.id], (
            "a method whose RETURN type is int was refused — the gate is reading "
            "a call signature as if it were a value type"
        )

    def test_an_undeclared_member_is_still_recovered(self) -> None:
        """Absent is not evidence: the gate never refuses when the type is absent."""
        member = _typed_sym("py:Holder.start", "start", "field", None)
        recovered = link_method_call_recovery(_one_candidate_ctx(member)).edges
        assert [e.dst for e in recovered] == [member.id]

    def test_a_project_class_typed_member_is_still_recovered(self) -> None:
        """An instance of a project class may define ``__call__``."""
        member = _typed_sym("py:Holder.start", "start", "field", "Handler")
        recovered = link_method_call_recovery(_one_candidate_ctx(member)).edges
        assert [e.dst for e in recovered] == [member.id]

    def test_a_callable_typed_member_is_still_recovered(self) -> None:
        """The case a blanket field refusal would destroy."""
        member = _typed_sym(
            "py:Holder.start", "start", "field", "Callable[[], None]",
        )
        recovered = link_method_call_recovery(_one_candidate_ctx(member)).edges
        assert [e.dst for e in recovered] == [member.id]

    def test_an_optional_scalar_is_refused_through_both_spellings(self) -> None:
        """``Optional[str]`` and ``str | None`` are the same declaration."""
        for sig in ("Optional[str]", "str | None", "typing.Optional[str]"):
            member = _typed_sym("py:Holder.start", "start", "field", sig)
            recovered = link_method_call_recovery(_one_candidate_ctx(member)).edges
            assert recovered == [], f"{sig!r} was not read as a non-callable"

    def test_a_parameterised_container_is_refused(self) -> None:
        """A ``list[str]`` instance is not callable either."""
        member = _typed_sym("py:Holder.start", "start", "field", "list[str]")
        recovered = link_method_call_recovery(_one_candidate_ctx(member)).edges
        assert recovered == []

    def test_a_wrapper_we_cannot_vouch_for_is_not_refused(self) -> None:
        """Under-refusal is the safe direction (L54).

        ``ClassVar[list[str]]`` is very likely non-callable, but the gate does
        not unwrap qualifiers it has not been taught, and guessing in the
        refusing direction is how recall is lost silently.
        """
        member = _typed_sym(
            "py:Holder.start", "start", "field", "ClassVar[list[str]]",
        )
        recovered = link_method_call_recovery(_one_candidate_ctx(member)).edges
        assert [e.dst for e in recovered] == [member.id]

    def test_refusing_one_candidate_lets_another_win(self) -> None:
        """The refusal drops a CANDIDATE, it does not abandon the call site.

        Two hinted classes both declare ``start``; one is an int field, the
        other a real method. The method must be recovered — otherwise the gate
        would trade a wrong edge for a missing one.
        """
        caller = _typed_sym("py:caller", "caller", "function", None, start=20, end=30)
        bad_cls = _typed_sym("py:Bad", "Bad", "class", None, start=1, end=10)
        good_cls = _typed_sym("py:Good", "Good", "class", None, start=11, end=19)
        bad = _typed_sym("py:Bad.start", "start", "field", "int")
        good = _typed_sym("py:Good.start", "start", "method", "(self) -> int")
        edges = [
            # The int field's hint is NEARER the call, so without the gate the
            # line-proximity tiebreaker picks it — this is the real failure mode.
            _edge(caller.id, bad_cls.id, "instantiates", line=22),
            _edge(caller.id, good_cls.id, "instantiates", line=5),
            _edge(bad_cls.id, bad.id, "contains", line=3),
            _edge(good_cls.id, good.id, "contains", line=13),
            _edge(caller.id, "python:external:0-0:start:unresolved", "calls", line=23),
        ]
        ctx = _ctx([caller, bad_cls, good_cls, bad, good], edges)
        recovered = link_method_call_recovery(ctx).edges
        assert [e.dst for e in recovered] == [good.id]


class TestAMemberChainReceiverIsNotTheClassHint:
    """WI-sulas. A producer stamping ``meta.receiver == "field_chain"`` says the
    call is ``v.p.m()``: its receiver is ``v.p``, so a class the caller
    instantiates is not the receiver and this linker's premise fails. Without
    the check, Swift's ``router.middlewares.add(..)`` recovers into
    ``Router.add``, which is wrong."""

    @staticmethod
    def _fixture(receiver: str | None) -> tuple[list[Symbol], list[Edge]]:
        main = _sym("k:App.kt:5-9:main:function", "main", "function", start=5, end=9)
        router = _sym("k:Router.kt:1-30:Router:class", "Router", "class",
                      path="Router.kt", start=1, end=30)
        router_add = _sym("k:Router.kt:10-20:Router.add:method", "Router.add",
                          "method", path="Router.kt", start=10, end=20)
        meta: dict = {"call_construct": "method"}
        if receiver is not None:
            meta["receiver"] = receiver
        call = Edge.create(
            src=main.id, dst="kotlin:external:0-0:add:unresolved",
            edge_type="calls", line=7, origin="test",
            evidence_type="ast_method_unresolved", origin_run_id="test", meta=meta,
        )
        edges = [
            _edge(main.id, router.id, "calls", line=6),
            _edge(router.id, router_add.id, "contains", line=10),
            call,
        ]
        return [main, router, router_add], edges

    def test_a_field_chain_receiver_recovers_nothing(self) -> None:
        symbols, edges = self._fixture("field_chain")
        assert link_method_call_recovery(_ctx(symbols, edges)).edges == []

    def test_control_without_the_stamp_it_recovers(self) -> None:
        symbols, edges = self._fixture(None)
        result = link_method_call_recovery(_ctx(symbols, edges))
        assert [e.dst for e in result.edges] == ["k:Router.kt:10-20:Router.add:method"]

    def test_another_receiver_value_is_unchanged(self) -> None:
        symbols, edges = self._fixture("external")
        result = link_method_call_recovery(_ctx(symbols, edges))
        assert [e.dst for e in result.edges] == ["k:Router.kt:10-20:Router.add:method"]


class TestACallOnTheParentIsNotTheClassHint:
    """``super.viewDidLoad()`` in a controller that also constructs a sibling
    controller: the receiver is the caller's own parent, which the inherited
    walk answers or leaves open. A class the caller constructs is not it, and
    binding there would reach the sibling controller's ``viewDidLoad``."""

    @staticmethod
    def _fixture(on_parent: bool) -> tuple[list[Symbol], list[Edge]]:
        caller = _sym("s:A.swift:5-9:Home.viewDidLoad:method", "Home.viewDidLoad",
                      "method", start=5, end=9)
        sibling = _sym("s:B.swift:1-30:Detail:class", "Detail", "class",
                       path="B.swift", start=1, end=30)
        sibling_load = _sym("s:B.swift:10-20:Detail.viewDidLoad:method",
                            "Detail.viewDidLoad", "method", path="B.swift",
                            start=10, end=20)
        meta: dict = {"call_construct": "method", "enclosing_class": "Home"}
        if on_parent:
            meta["super_receiver"] = True
        call = Edge.create(
            src=caller.id, dst="swift:external:0-0:viewDidLoad:unresolved",
            edge_type="calls", line=6, origin="test",
            evidence_type="ast_method_unresolved", origin_run_id="test", meta=meta,
        )
        edges = [
            _edge(caller.id, sibling.id, "calls", line=8),
            _edge(sibling.id, sibling_load.id, "contains", line=10),
            call,
        ]
        return [caller, sibling, sibling_load], edges

    def test_a_call_on_the_parent_recovers_nothing(self) -> None:
        symbols, edges = self._fixture(on_parent=True)
        assert link_method_call_recovery(_ctx(symbols, edges)).edges == []

    def test_control_the_same_call_on_another_receiver_recovers(self) -> None:
        symbols, edges = self._fixture(on_parent=False)
        result = link_method_call_recovery(_ctx(symbols, edges))
        assert [e.dst for e in result.edges] == [
            "s:B.swift:10-20:Detail.viewDidLoad:method",
        ]


def test_a_stub_an_earlier_linker_resolved_gets_no_second_answer() -> None:
    """``Protocol.read(new RedisInputStream(is))``: the stub ``read`` was bound
    to ``Protocol.read`` by its qualifier. The class the caller constructs on
    that line also declares ``read``; it is not a second callee."""
    main = _sym("j:T.java:5-9:T.run:method", "T.run", "method", language="java", start=5, end=9)
    stream = _sym("j:S.java:1-30:Stream:class", "Stream", "class", language="java", path="S.java", end=30)
    stream_read = _sym("j:S.java:10-20:Stream.read:method", "Stream.read", "method",
                       language="java", path="S.java", start=10, end=20)
    protocol_read = _sym("j:P.java:10-20:Protocol.read:method", "Protocol.read", "method",
                         language="java", path="P.java", start=10, end=20)
    stub = _edge(main.id, "java:external:0-0:read:unresolved", "calls", line=7,
                 evidence_type="ast_method_unresolved")
    built = _edge(main.id, stream.id, "instantiates", line=7)
    contains = _edge(stream.id, stream_read.id, "contains", line=10)
    symbols = [main, stream, stream_read, protocol_read]
    (recovered,) = link_method_call_recovery(_ctx(symbols, [stub, built, contains])).edges
    assert recovered.dst == stream_read.id
    answered = Edge.create(
        src=main.id, dst=protocol_read.id, edge_type="calls", line=7, origin="earlier-linker",
        origin_run_id="r", evidence_type="ast_call", is_resolved=True,
        derived_from=[stub.id, protocol_read.id], resolved_by="qualified",
    )
    assert link_method_call_recovery(_ctx(symbols, [stub, built, contains, answered])).edges == []



def test_a_stub_stated_as_consumed_gets_no_second_answer() -> None:
    """An earlier linker found the stub answered by an edge another producer
    already held, and said so on the stub (``consumed_by``): it is answered
    as a stub named in a ``derived_from`` is."""
    main = _sym("j:T.java:5-9:T.run:method", "T.run", "method", language="java", start=5, end=9)
    stream = _sym("j:S.java:1-30:Stream:class", "Stream", "class", language="java", path="S.java", end=30)
    stream_read = _sym("j:S.java:10-20:Stream.read:method", "Stream.read", "method",
                       language="java", path="S.java", start=10, end=20)
    stub = _edge(main.id, "java:external:0-0:read:unresolved", "calls", line=7,
                 evidence_type="ast_method_unresolved")
    built = _edge(main.id, stream.id, "instantiates", line=7)
    contains = _edge(stream.id, stream_read.id, "contains", line=10)
    stub.meta = {**(stub.meta or {}), "consumed_by": {"earlier-linker": "j:P.java:10-20:Protocol.read:method"}}
    assert link_method_call_recovery(_ctx([main, stream, stream_read], [stub, built, contains])).edges == []

def test_of_a_classs_overloads_the_one_that_takes_the_arguments_is_recovered() -> None:
    """``Builder().addHeader("a: b")``: the class declares ``addHeader(line)``
    and, after it, ``addHeader(name, value)``. The call writes one argument."""
    from hypergumbo_core.analyze.base import make_unresolved_edge
    from hypergumbo_core.overload_arity import parameter_entry

    main = _sym("k:App.kt:5-9:main:function", "main", "function", start=5, end=9)
    cls = _sym("k:B.kt:1-30:Builder:class", "Builder", "class", path="B.kt", end=30)
    one = _sym("k:B.kt:3-4:Builder.addHeader:method", "Builder.addHeader", "method",
               path="B.kt", start=3, end=4)
    one.meta = {"parameters": [parameter_entry("line")]}
    two = _sym("k:B.kt:6-7:Builder.addHeader:method", "Builder.addHeader", "method",
               path="B.kt", start=6, end=7)
    two.meta = {"parameters": [parameter_entry("name"), parameter_entry("value")]}
    built = _edge(main.id, cls.id, "calls", line=7)
    contains = [_edge(cls.id, one.id, "contains", line=3), _edge(cls.id, two.id, "contains", line=6)]

    def recovered(argument_count: int | None) -> list[str]:
        stub = make_unresolved_edge(
            "kotlin", main.id, "addHeader", 7, "test-pass", "test-run",
            call_construct="method", argument_count=argument_count,
        )
        ctx = _ctx([main, cls, one, two], [built, *contains, stub])
        return [e.dst for e in link_method_call_recovery(ctx).edges]

    assert recovered(1) == [one.id]
    assert recovered(2) == [two.id]
    assert recovered(None) == [two.id]
    assert recovered(4) == []
    # The caller already reaches an overload of the name on that class: the
    # construction's call is answered, and this stub is another receiver's.
    answered = _edge(main.id, two.id, "calls", line=7)
    stub = make_unresolved_edge(
        "kotlin", main.id, "addHeader", 9, "test-pass", "test-run",
        call_construct="method", argument_count=1,
    )
    ctx = _ctx([main, cls, one, two], [built, *contains, answered, stub])
    assert link_method_call_recovery(ctx).edges == []
    # Nor is a class hinted further away tried in its place.
    other = _sym("k:O.kt:1-30:Other:class", "Other", "class", path="O.kt", end=30)
    other_add = _sym("k:O.kt:3-4:Other.addHeader:method", "Other.addHeader", "method",
                     path="O.kt", start=3, end=4)
    ctx = _ctx(
        [main, cls, one, two, other, other_add],
        [built, *contains, answered, stub, _edge(main.id, other.id, "calls", line=30),
         _edge(other.id, other_add.id, "contains", line=3)],
    )
    assert link_method_call_recovery(ctx).edges == []


# ── A PHP property is not what a call by its name reaches (WI-sikih) ──
#
# PHP's ``$o->m()`` calls the method ``m`` (or ``__call``); a property's value
# is called as ``($o->m)()``. Without the refusal, ``$this->user()`` and the
# global ``config()`` bind to the properties ``user`` / ``config`` (PHP
# promoted constructor properties) of a class the caller constructs.


def _php_ctx(*members: Symbol) -> tuple[Symbol, LinkerContext]:
    caller = _sym("php:r.php:20-30:R.rules:method", "R.rules", "method",
                  language="php", path="r.php", start=20, end=30)
    holder = _sym("php:h.php:1-10:H:class", "H", "class", language="php",
                  path="h.php", start=1, end=10)
    edges = [
        _edge(caller.id, holder.id, "instantiates", line=21),
        *(_edge(holder.id, m.id, "contains", line=3) for m in members),
        _edge(caller.id, "php:external:0-0:user:unresolved", "calls", line=22),
    ]
    return caller, _ctx([caller, holder, *members], edges)


class TestPhpPropertyIsNoCallTarget:
    def test_a_php_property_is_not_recovered(self) -> None:
        prop = _sym("php:h.php:3-3:H.user:field", "H.user", "field",
                    language="php", path="h.php", start=3, end=3)
        _caller, ctx = _php_ctx(prop)
        assert link_method_call_recovery(ctx).edges == []

    def test_the_method_beside_a_same_named_php_property_is_recovered(self) -> None:
        prop = _sym("php:h.php:3-3:H.user:field", "H.user", "field",
                    language="php", path="h.php", start=3, end=3)
        method = _sym("php:h.php:4-6:H.user:method", "H.user", "method",
                      language="php", path="h.php", start=4, end=6)
        _caller, ctx = _php_ctx(method, prop)
        assert [e.dst for e in link_method_call_recovery(ctx).edges] == [method.id]

    def test_a_field_of_another_language_is_still_recovered(self) -> None:
        # Control: a Python field may hold a callable (WI-fihun's polarity).
        member = _typed_sym("py:Holder.start", "start", "field", None)
        recovered = link_method_call_recovery(_one_candidate_ctx(member)).edges
        assert [e.dst for e in recovered] == [member.id]


class TestLanguagesOutOfRecovery:
    """A language whose analyzer reports every receiver it can type takes no class hint.

    Dart's adapter (ADR-0064) stamps ``receiver_type_hint`` wherever Dart's
    own evidence types a receiver; what it leaves unstamped is a value it
    cannot type (a field, an untyped local, a call's result) or a bare call.
    The class hint then names a class the caller merely constructs, and the
    binds it makes are wrong far more often than right, so Dart opts out (an
    owner ruling).
    """

    def _dart_case(self, language: str) -> list:
        prefix = language
        main = _sym(f"{prefix}:a.x:5-9:main:function", "main", "function",
                    language=language, path="a.x", start=5, end=9)
        cls = _sym(f"{prefix}:l.x:1-30:LockFile:class", "LockFile", "class",
                   language=language, path="l.x", start=1, end=30)
        parse = _sym(f"{prefix}:l.x:10-20:LockFile.parse:method", "LockFile.parse",
                     "method", language=language, path="l.x", start=10, end=20)
        edges = [
            _edge(main.id, cls.id, "instantiates", line=6),
            _edge(cls.id, parse.id, "contains", line=10),
            _edge(main.id, f"{prefix}:external:0-0:parse:unresolved", "calls",
                  line=7, evidence_type="ast_method_unresolved"),
        ]
        return [[main, cls, parse], edges]

    def test_a_dart_caller_takes_no_class_hint(self) -> None:
        symbols, edges = self._dart_case("dart")
        assert link_method_call_recovery(_ctx(symbols, edges)).edges == []

    def test_the_same_shape_in_another_language_still_recovers(self) -> None:
        symbols, edges = self._dart_case("kotlin")
        result = link_method_call_recovery(_ctx(symbols, edges))
        assert [e.dst for e in result.edges] == [symbols[2].id]

    def test_the_named_set(self) -> None:
        from hypergumbo_core.linkers.method_call_recovery import (
            _LANGUAGES_OUT_OF_RECOVERY,
        )
        assert _LANGUAGES_OUT_OF_RECOVERY == frozenset({"dart"})


class TestAReceiverTheProducerDescribedIsNotGuessed:
    """WI-sisam. The python analyzer states where an untyped receiver's value
    comes from: ``receiver_builtin_value`` (a literal, or a local holding only
    builtin values) and ``receiver_produced_by`` (the callable whose result it
    is). The class hint is refused on the first and kept on the second only
    when the named callable is the hinted class, one of its members, or a
    callable whose declared return type names the class or a class it
    extends. Without this, ``f"{int(v):,}".replace(..)`` and
    ``F.col(c).max()`` in a method that constructs a ``Series`` bind to
    ``Series.replace`` / ``Series.max``.
    """

    @staticmethod
    def _fixture(**facts: object) -> tuple[list[Symbol], list[Edge]]:
        main = _sym("py:app.py:5-9:describe:function", "describe", "function",
                    language="python", path="app.py", start=5, end=9)
        series = _sym("py:s.py:1-30:Series:class", "Series", "class",
                      language="python", path="s.py", start=1, end=30)
        series_max = _sym("py:s.py:10-12:Series.max:method", "Series.max",
                          "method", language="python", path="s.py", start=10, end=12)
        factory = _sym("py:s.py:14-16:Series.from_list:method", "Series.from_list",
                       "method", language="python", path="s.py", start=14, end=16)
        call = Edge.create(
            src=main.id, dst="python:external:0-0:max:unresolved",
            edge_type="calls", line=7, origin="test",
            evidence_type="ast_call_direct", origin_run_id="test",
            meta={"call_construct": "method", **facts},
        )
        edges = [
            _edge(main.id, series.id, "instantiates", line=6),
            _edge(series.id, series_max.id, "contains", line=10),
            _edge(series.id, factory.id, "contains", line=14),
            call,
        ]
        return [main, series, series_max, factory], edges

    def _recovered(self, **facts: object) -> list[str]:
        symbols, edges = self._fixture(**facts)
        return [e.dst for e in link_method_call_recovery(_ctx(symbols, edges)).edges]

    def test_control_an_undescribed_receiver_is_recovered(self) -> None:
        assert self._recovered() == ["py:s.py:10-12:Series.max:method"]

    def test_a_builtin_receiver_recovers_nothing(self) -> None:
        assert self._recovered(receiver_builtin_value=True) == []

    def test_only_a_true_builtin_flag_refuses(self) -> None:
        assert self._recovered(receiver_builtin_value="yes") == [
            "py:s.py:10-12:Series.max:method",
        ]

    def test_another_callables_result_recovers_nothing(self) -> None:
        assert self._recovered(receiver_produced_by="col") == []

    def test_the_hinted_classs_construction_is_recovered(self) -> None:
        assert self._recovered(receiver_produced_by="Series") == [
            "py:s.py:10-12:Series.max:method",
        ]

    def test_a_member_of_the_hinted_class_is_recovered(self) -> None:
        assert self._recovered(receiver_produced_by="from_list") == [
            "py:s.py:10-12:Series.max:method",
        ]

    def test_an_empty_producer_states_nothing(self) -> None:
        assert self._recovered(receiver_produced_by="") == [
            "py:s.py:10-12:Series.max:method",
        ]

    def test_refusing_one_hint_lets_one_that_can_produce_win(self) -> None:
        """The refusal drops a candidate, not the site: ``e = Expr.col(..)``
        beside a nearer ``Series`` keeps ``Expr.max``."""
        symbols, edges = self._fixture(receiver_produced_by="col")
        expr = _sym("py:e.py:1-30:Expr:class", "Expr", "class",
                    language="python", path="e.py", start=1, end=30)
        expr_max = _sym("py:e.py:10-12:Expr.max:method", "Expr.max", "method",
                        language="python", path="e.py", start=10, end=12)
        expr_col = _sym("py:e.py:14-16:Expr.col:method", "Expr.col", "method",
                        language="python", path="e.py", start=14, end=16)
        edges += [
            _edge(symbols[0].id, expr.id, "instantiates", line=2),
            _edge(expr.id, expr_max.id, "contains", line=10),
            _edge(expr.id, expr_col.id, "contains", line=14),
        ]
        result = link_method_call_recovery(
            _ctx([*symbols, expr, expr_max, expr_col], edges),
        )
        assert [e.dst for e in result.edges] == [expr_max.id]

    def test_a_producer_declared_to_return_the_class_is_recovered(self) -> None:
        """``d = declaration_from_map(m)`` with ``-> Optional[Declaration]``:
        the declared return type names the hinted class, so the hint stands.
        Control: the same producer declared to return another type refuses."""
        def recovered(return_type: str) -> list[str]:
            symbols, edges = self._fixture(receiver_produced_by="series_from_map")
            producer = _sym("py:m.py:1-3:series_from_map:function",
                            "series_from_map", "function", language="python",
                            path="m.py", start=1, end=3)
            producer.meta = {"return_type": return_type}
            result = link_method_call_recovery(_ctx([*symbols, producer], edges))
            return [e.dst for e in result.edges]

        assert recovered("Optional['Series']") == ["py:s.py:10-12:Series.max:method"]
        assert recovered("Frame") == []

    def test_another_languages_declared_return_keeps_no_hint(self) -> None:
        """The return types read are those of the stub's language: a Rust
        ``fn series_from_map(..) -> Series`` or a C# ``Series
        series_from_map()`` in the same repository (a PyO3 or pythonnet
        binding) says nothing about the Python callable of that name."""
        for language in ("rust", "csharp"):
            symbols, edges = self._fixture(receiver_produced_by="series_from_map")
            foreign = _sym(f"{language}:m.x:1-3:series_from_map:function",
                           "series_from_map", "function", language=language,
                           path="m.x", start=1, end=3)
            foreign.meta = {"return_type": "Series"}
            result = link_method_call_recovery(_ctx([*symbols, foreign], edges))
            assert [e.dst for e in result.edges] == [], language

    def test_a_producer_declared_to_return_a_base_of_the_class_is_recovered(
        self,
    ) -> None:
        """``env = self.get()`` with ``-> Env`` in a caller that constructs
        ``VirtualEnv(Env)``: the receiver may be that subclass, so the hint
        stands. Control: a base the class does not extend refuses; a cycle of
        ``extends`` edges ends the walk."""
        def recovered(return_type: str, *, cycle: bool = False) -> list[str]:
            symbols, edges = self._fixture(receiver_produced_by="get")
            base = _sym("py:b.py:1-30:Frame:class", "Frame", "class",
                        language="python", path="b.py", start=1, end=30)
            root = _sym("py:r.py:1-30:Root:class", "Root", "class",
                        language="python", path="r.py", start=1, end=30)
            getter = _sym("py:m.py:1-3:Mgr.get:method", "Mgr.get", "method",
                          language="python", path="m.py", start=1, end=3)
            getter.meta = {"return_type": return_type}
            edges += [
                _edge(symbols[1].id, base.id, "extends", line=1),
                _edge(base.id, root.id, "extends", line=1),
            ]
            if cycle:
                edges.append(_edge(root.id, symbols[1].id, "extends", line=1))
            result = link_method_call_recovery(
                _ctx([*symbols, base, root, getter], edges),
            )
            return [e.dst for e in result.edges]

        assert recovered("Frame") == ["py:s.py:10-12:Series.max:method"]
        assert recovered("Root", cycle=True) == ["py:s.py:10-12:Series.max:method"]
        assert recovered("Other", cycle=True) == []


class TestAReceiverATypeTestNarrowedIsNotGuessed:
    """WI-sisam. ``receiver_instance_of`` (python: an ``isinstance`` the call
    sits under) names the types every non-builtin value the receiver holds is
    an instance of. A class hint stays only when the hinted class can be such
    an instance: it is one of the types, it extends one (an ``extends`` edge
    or a base its declaration names), its own lineage leaves the repository
    for a base whose ancestors no one here can read, or a type is one
    ``isinstance`` answers by structure or registration (a stdlib ABC, a
    repository ``ABC`` or ``Protocol``). Without this, polars ``lit`` binds
    ``value.replace(tzinfo=..)`` under ``isinstance(value, datetime)`` and
    ``value.item()`` under ``isinstance(value, np.generic)`` to
    ``Series.replace`` / ``Series.item``.
    """

    _SERIES_MAX = "py:s.py:10-12:Series.max:method"

    @staticmethod
    def _fixture(
        series_bases: list[str] | None = None, **facts: object,
    ) -> tuple[list[Symbol], list[Edge]]:
        symbols, edges = TestAReceiverTheProducerDescribedIsNotGuessed._fixture(
            **facts,
        )
        if series_bases is not None:
            symbols[1].meta = {"base_classes": series_bases}
        return symbols, edges

    def _recovered(
        self, series_bases: list[str] | None = None,
        extra: list[Symbol] | None = None, **facts: object,
    ) -> list[str]:
        symbols, edges = self._fixture(series_bases, **facts)
        result = link_method_call_recovery(_ctx([*symbols, *(extra or [])], edges))
        return [e.dst for e in result.edges]

    def test_another_type_recovers_nothing(self) -> None:
        assert self._recovered(receiver_instance_of=["datetime"]) == []

    def test_the_hinted_class_among_the_types_is_recovered(self) -> None:
        assert self._recovered(receiver_instance_of=["datetime", "Series"]) == [
            self._SERIES_MAX,
        ]

    def test_a_base_the_class_extends_in_the_repository_is_recovered(self) -> None:
        """Control: a cycle of ``extends`` edges ends the walk."""
        symbols, edges = self._fixture(receiver_instance_of=["Frame"])
        base = _sym("py:b.py:1-30:Frame:class", "Frame", "class",
                    language="python", path="b.py", start=1, end=30)
        edges += [
            _edge(symbols[1].id, base.id, "extends", line=1),
            _edge(base.id, symbols[1].id, "extends", line=1),
        ]
        result = link_method_call_recovery(_ctx([*symbols, base], edges))
        assert [e.dst for e in result.edges] == [self._SERIES_MAX]

    def test_a_base_outside_the_repository_is_recovered(self) -> None:
        """``class Series(pd.DataFrame)``: what ``DataFrame`` extends is not
        read here, so any type may be among its ancestors; a builtin base
        (``dict``) is not followed either."""
        assert self._recovered(
            ["pd.DataFrame"], receiver_instance_of=["NDFrame"],
        ) == [self._SERIES_MAX]
        assert self._recovered(
            ["builtins.dict"], receiver_instance_of=["datetime"],
        ) == [self._SERIES_MAX]

    def test_marker_bases_and_repository_bases_close_the_lineage(self) -> None:
        """``object``, ``Generic[..]`` and ``ABC`` say nothing past
        themselves, and a base that is an ancestor in the repository is read
        through its own declaration. Every class is an ``object``, and one
        that names ``ABC`` is an ``ABC``."""
        def recovered(narrowed: str) -> list[str]:
            symbols, edges = self._fixture(receiver_instance_of=[narrowed])
            base = _sym("py:b.py:1-30:Frame:class", "Frame", "class",
                        language="python", path="b.py", start=1, end=30)
            base.meta = {"base_classes": ["object"]}
            symbols[1].meta = {"base_classes": ["pkg.Frame", "Generic[T]", "ABC"]}
            edges.append(_edge(symbols[1].id, base.id, "extends", line=1))
            result = link_method_call_recovery(_ctx([*symbols, base], edges))
            return [e.dst for e in result.edges]

        assert recovered("datetime") == []
        assert recovered("object") == [self._SERIES_MAX]
        assert recovered("ABC") == [self._SERIES_MAX]

    def test_a_structural_stdlib_type_is_recovered(self) -> None:
        """``isinstance(v, Iterable)`` is true of any class with
        ``__iter__``, declared base or not."""
        assert self._recovered(
            receiver_instance_of=["Iterable"],
        ) == [self._SERIES_MAX]

    def test_a_repository_abc_or_protocol_is_recovered(self) -> None:
        """A repository ``ABC`` can ``register`` a class and a ``Protocol``
        is matched by structure: neither shows on the class's lineage.
        Control: a plain repository class of that name refuses."""
        def recovered(bases: list[str]) -> list[str]:
            other = _sym("py:p.py:1-30:Sized2:class", "Sized2", "class",
                         language="python", path="p.py", start=1, end=30)
            other.meta = {"base_classes": bases}
            return self._recovered(extra=[other], receiver_instance_of=["Sized2"])

        assert recovered(["typing.Protocol"]) == [self._SERIES_MAX]
        assert recovered(["abc.ABC"]) == [self._SERIES_MAX]
        assert recovered(["Base"]) == []

    def test_a_type_test_beside_a_producer_keeps_what_either_allows(self) -> None:
        """``if isinstance(v, datetime): .. v = v.astimezone(u) .. v.m()``:
        the receiver is a ``datetime`` or what ``astimezone`` returns."""
        assert self._recovered(
            receiver_instance_of=["datetime"], receiver_produced_by="col",
        ) == []
        assert self._recovered(
            receiver_instance_of=["datetime"], receiver_produced_by="from_list",
        ) == [self._SERIES_MAX]

    def test_sites_that_differ_state_no_type_test(self) -> None:
        """One edge for two sites: a type test only one site made, or one
        made where only one site names a producer, is no fact of the edge."""
        assert self._recovered(
            receiver_instance_of_values=[None, ["datetime"]],
        ) == [self._SERIES_MAX]
        assert self._recovered(
            receiver_instance_of=["datetime"],
            receiver_produced_by_values=[None, "astimezone"],
        ) == [self._SERIES_MAX]

    def test_a_malformed_type_test_states_nothing(self) -> None:
        assert self._recovered(receiver_instance_of=[]) == [self._SERIES_MAX]
        assert self._recovered(receiver_instance_of="datetime") == [self._SERIES_MAX]
        assert self._recovered(receiver_instance_of=["datetime", 3]) == [
            self._SERIES_MAX,
        ]


class TestASwiftCallIsBoundOnlyWhereItsLabelsBind:
    """The Alamofire ``validate(statusCode:)`` shape:
    ``Req().validate(status: 200)`` beside ``validate(_ range: Int)`` and
    ``validate(_ s: String, z: Int = 0)``. The labels bind neither overload,
    so the recovery binds none: it asks the inherited-calls pass's own screen
    (``overload_arity.screened``) in a language that binds by label."""

    def _recovered(self, arguments: list[dict[str, object]]) -> tuple[list[str], object]:
        from hypergumbo_core.analyze.base import make_unresolved_edge
        from hypergumbo_core.overload_arity import parameter_entry

        caller = _sym("swift:b.swift:1-4:c1:function", "c1", "function",
                      language="swift", path="b.swift", start=1, end=4)
        cls = _sym("swift:a.swift:1-5:Req:class", "Req", "class",
                   language="swift", path="a.swift", start=1, end=5)
        by_int = _sym("swift:a.swift:3-3:Req.validate:method", "Req.validate", "method",
                      language="swift", path="a.swift", start=3, end=3)
        by_int.meta = {"arg_labels": [None], "parameters": [parameter_entry("range", "Int")]}
        by_str = _sym("swift:a.swift:4-4:Req.validate:method", "Req.validate", "method",
                      language="swift", path="a.swift", start=4, end=4)
        by_str.meta = {
            "arg_labels": [None, "z"],
            "parameters": [parameter_entry("s", "String"),
                           parameter_entry("z", "Int", default=True)],
        }
        stub = make_unresolved_edge(
            "swift", caller.id, "validate", 3, "test-pass", "test-run",
            call_construct="method", argument_count=len(arguments), arguments=arguments,
        )
        edges = [
            _edge(caller.id, cls.id, "calls", line=3),
            _edge(cls.id, by_int.id, "contains", line=3),
            _edge(cls.id, by_str.id, "contains", line=4),
            stub,
        ]
        result = link_method_call_recovery(_ctx([caller, cls, by_int, by_str], edges))
        return [e.dst for e in result.edges], result.refused

    def test_labels_no_overload_binds_bind_nothing(self) -> None:
        assert self._recovered([{"label": "status"}]) == ([], [])

    def test_labels_one_overload_binds_bind_it(self) -> None:
        """Control: ``z:`` after an unlabelled argument binds only the second."""
        assert self._recovered([{}, {"label": "z"}]) == (
            ["swift:a.swift:4-4:Req.validate:method"], [],
        )

    def test_labels_several_overloads_bind_are_a_tie(self) -> None:
        """``validate(x)``: both take one unlabelled argument and nothing is
        known of it, so the stub keeps both and no edge is drawn."""
        edges, refused = self._recovered([{}])
        assert edges == []
        assert [ids for _, ids in refused] == [[
            "swift:a.swift:3-3:Req.validate:method", "swift:a.swift:4-4:Req.validate:method",
        ]]


class TestNoCallOnAnInstanceRunsAnInitializer:
    """A class the caller constructs never answers a stub with its
    initializer: a Swift ``.init(..)`` in argument position (Alamofire
    ``Session(.., interceptor: .init(..))``) names the parameter's type, which
    the enclosing construction's type is not."""

    def test_an_initializer_is_no_recovered_member(self) -> None:
        caller = _sym("swift:T.swift:1-9:t:function", "t", "function",
                      language="swift", path="T.swift", start=1, end=9)
        cls = _sym("swift:S.swift:1-30:Session:class", "Session", "class",
                   language="swift", path="S.swift", start=1, end=30)
        init = _sym("swift:S.swift:2-4:Session.init:constructor", "Session.init",
                    "constructor", language="swift", path="S.swift", start=2, end=4)
        request = _sym("swift:S.swift:10-12:Session.request:method", "Session.request",
                       "method", language="swift", path="S.swift", start=10, end=12)
        edges = [
            _edge(caller.id, cls.id, "instantiates", line=3),
            _edge(cls.id, init.id, "contains", line=2),
            _edge(cls.id, request.id, "contains", line=10),
            _edge(caller.id, "swift:external:0-0:init:unresolved", "calls", line=3),
            # Control: a method of the class is still recovered.
            _edge(caller.id, "swift:external:0-0:request:unresolved", "calls", line=4),
        ]
        result = link_method_call_recovery(_ctx([caller, cls, init, request], edges))
        assert [e.dst for e in result.edges] == [request.id]

    def test_no_language_initializer_is_a_recovered_member(self) -> None:
        """The rule keys on the initializer, not on Swift: a Python
        ``__init__`` and a Kotlin constructor never answer a stub of their
        name either, while a method of the same class still does."""
        for language, ext, init_name, init_kind in (
            ("python", "py", "__init__", "method"),
            ("kotlin", "kt", "Conn.init", "constructor"),
        ):
            path = f"conn.{ext}"
            caller = _sym(f"{language}:main.{ext}:1-9:main:function", "main", "function",
                          language=language, path=f"main.{ext}", start=1, end=9)
            cls = _sym(f"{language}:{path}:1-30:Conn:class", "Conn", "class",
                       language=language, path=path, start=1, end=30)
            init = _sym(f"{language}:{path}:2-4:{init_name}:{init_kind}",
                        f"Conn.{init_name}" if language == "python" else init_name,
                        init_kind, language=language, path=path, start=2, end=4)
            connect = _sym(f"{language}:{path}:10-12:Conn.connect:method", "Conn.connect",
                           "method", language=language, path=path, start=10, end=12)
            short = init_name.rsplit(".", 1)[-1]
            edges = [
                _edge(caller.id, cls.id, "instantiates", line=3),
                _edge(cls.id, init.id, "contains", line=2),
                _edge(cls.id, connect.id, "contains", line=10),
                _edge(caller.id, f"{language}:external:0-0:{short}:unresolved", "calls", line=3),
                _edge(caller.id, f"{language}:external:0-0:connect:unresolved", "calls", line=4),
            ]
            result = link_method_call_recovery(_ctx([caller, cls, init, connect], edges))
            assert [e.dst for e in result.edges] == [connect.id], language
