# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/swift.py
"""A backquoted Swift name is the name without its backquotes (WI-balib).

``func `default`()`` declares the method a call spells ``self.default()`` or
``self.`default`()``: the backquotes only let a keyword be a name. Every place
that compares a declared name with a used one reads it without them -- the
symbol's name and its owner's, the call's callee and receiver, a local binding
and its use, an argument label -- so a call reaches the declaration whichever
spelling either side writes. A raw identifier that is no identifier without
its backquotes (```a.b```) keeps them.
"""
from __future__ import annotations

from pathlib import Path

from _swift_linked import analyze_and_link
from hypergumbo_lang_mainstream.swift import _swift_unescaped

SOURCE = (
    "struct Foo {\n"
    "    func run() {}\n"
    "}\n"
    "struct S {\n"
    "    func `default`() {}\n"
    "    func plain() {}\n"
    "    func bare() { self.default(); self.plain() }\n"
    "    func quoted() { self.`default`() }\n"
    "    func local() {\n"
    "        let `foo` = Foo()\n"
    "        foo.run()\n"
    "    }\n"
    "}\n"
    "struct `Type` {\n"
    "    func m() {}\n"
    "    func c() { m() }\n"
    "}\n"
    "struct L {\n"
    "    init(`default` x: Int) {}\n"
    "    init(other x: Int) {}\n"
    "}\n"
    "func build() { _ = L(default: 1) }\n"
    "func `a.b`() {}\n"
)


def _run(tmp_path: Path):
    root = tmp_path / "bq"
    root.mkdir()
    (root / "a.swift").write_text(SOURCE)
    result = analyze_and_link(root)
    by_name: dict[str, list] = {}
    for sym in result.symbols:
        by_name.setdefault(sym.name, []).append(sym)
    return result, by_name


def _calls(result, src_id: str) -> list[str]:
    return [e.dst for e in result.edges if e.edge_type == "calls" and e.src == src_id]


class TestDeclaredNames:
    def test_a_backquoted_declaration_is_named_without_its_backquotes(
        self, tmp_path: Path,
    ) -> None:
        _, by_name = _run(tmp_path)
        assert "S.default" in by_name, sorted(by_name)
        assert "S.`default`" not in by_name
        assert [s.qualified_name for s in by_name["S.default"]] == ["S.default"]

    def test_a_backquoted_type_names_its_members(self, tmp_path: Path) -> None:
        _, by_name = _run(tmp_path)
        assert by_name["Type"][0].kind == "struct"
        assert "Type.m" in by_name and "Type.c" in by_name, sorted(by_name)

    def test_a_raw_identifier_that_needs_its_backquotes_keeps_them(
        self, tmp_path: Path,
    ) -> None:
        _, by_name = _run(tmp_path)
        assert "`a.b`" in by_name, sorted(by_name)

    def test_the_unescaping_rule(self) -> None:
        assert _swift_unescaped("`default`") == "default"
        assert _swift_unescaped("Outer.`Type`") == "Outer.Type"
        assert _swift_unescaped("`a.b`") == "`a.b`"
        assert _swift_unescaped("`1st`") == "`1st`"
        assert _swift_unescaped("plain") == "plain"


class TestCallsReachThem:
    def test_both_spellings_of_the_call_reach_the_method(self, tmp_path: Path) -> None:
        result, by_name = _run(tmp_path)
        target = by_name["S.default"][0].id
        bare = _calls(result, by_name["S.bare"][0].id)
        # Reach: the control call in the same body binds to its method.
        assert by_name["S.plain"][0].id in bare, bare
        assert target in bare, bare
        quoted = _calls(result, by_name["S.quoted"][0].id)
        assert target in quoted, quoted

    def test_a_backquoted_local_types_its_unquoted_use(self, tmp_path: Path) -> None:
        result, by_name = _run(tmp_path)
        dsts = _calls(result, by_name["S.local"][0].id)
        assert by_name["Foo.run"][0].id in dsts, dsts

    def test_a_bare_call_in_a_backquoted_type_reaches_its_member(
        self, tmp_path: Path,
    ) -> None:
        result, by_name = _run(tmp_path)
        dsts = _calls(result, by_name["Type.c"][0].id)
        assert by_name["Type.m"][0].id in dsts, dsts

    def test_a_backquoted_argument_label_chooses_its_init(self, tmp_path: Path) -> None:
        result, by_name = _run(tmp_path)
        inits = sorted(by_name["L.init"], key=lambda s: s.span.start_line)
        assert len(inits) == 2
        assert inits[0].meta["arg_labels"] == ["default"]
        dsts = _calls(result, by_name["build"][0].id)
        assert dsts == [inits[0].id], dsts
