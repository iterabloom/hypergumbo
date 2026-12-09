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
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX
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
        # A construction: ``instantiates`` the type, and a ``calls`` marked
        # ``call_construct="constructor"`` to the init the label chooses.
        dsts = sorted(
            (e.edge_type, e.dst, (e.meta or {}).get("call_construct")) for e in result.edges
            if e.edge_type in ("instantiates", "calls") and e.src == by_name["build"][0].id
            and e.dst in (by_name["L"][0].id, inits[0].id, inits[1].id)
        )
        assert dsts == [
            ("calls", inits[0].id, "constructor"), ("instantiates", by_name["L"][0].id, "function"),
        ], dsts


def _ids(tmp_path: Path, tag: str, source: str) -> dict[str, list[str | None]]:
    root = tmp_path / tag
    root.mkdir()
    (root / "a.swift").write_text(source)
    out: dict[str, list[str | None]] = {}
    for sym in analyze_and_link(root).symbols:
        out.setdefault(sym.name, []).append(sym.stable_id)
    return out


class TestTheStableIdHashesTheName:
    """Scheme v21: the hash reads the name without backquotes, in the symbol's
    own slot and in the scope labels of what it encloses."""

    QUOTED = (
        "struct `T` {\n"
        "    func `run`() { func h() {} }\n"
        "    var `count`: Int { func k() -> Int { 0 }; return k() }\n"
        "    let `store`: Int = 0\n"
        "    subscript(`default` k: Int) -> Int { k }\n"
        "}\n"
        "enum E { case `foo` }\n"
        "protocol P { func `go`() }\n"
    )
    PLAIN = (
        "struct T {\n"
        "    func run() { func h() {} }\n"
        "    var count: Int { func k() -> Int { 0 }; return k() }\n"
        "    let store: Int = 0\n"
        "    subscript(default k: Int) -> Int { k }\n"
        "}\n"
        "enum E { case foo }\n"
        "protocol P { func go() }\n"
    )

    def test_quoted_and_plain_spellings_hash_alike(self, tmp_path: Path) -> None:
        quoted = _ids(tmp_path, "q", self.QUOTED)
        plain = _ids(tmp_path, "p", self.PLAIN)
        names = [
            "T", "T.run", "T.h", "T.count", "T.k", "T.store", "T.subscript(default:)", "E.foo", "P.go",
        ]
        for name in names:
            assert name in quoted and name in plain, (name, sorted(quoted), sorted(plain))
            assert quoted[name] == plain[name], name

    def test_an_unquoted_name_hashes_what_it_did(self, tmp_path: Path) -> None:
        """Control: the probe's ``struct T { func run() {} }`` at ``a.swift``."""
        ids = _ids(tmp_path, "c", "struct T { func run() {} }\n")
        assert ids["T.run"] == [f"{STABLE_ID_PREFIX}71cc4fe4f6eab95c"]
