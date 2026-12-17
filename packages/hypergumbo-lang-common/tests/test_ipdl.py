# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/ipdl.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/_idl_text.py
"""The IPDL analyzer reads protocols, messages and data types with no build."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.analyze.base import AnalysisResult, make_file_id
from hypergumbo_core.ir import Symbol
from hypergumbo_lang_common._idl_text import TokenReader, joined, split_at_commas, tokenize
from hypergumbo_lang_common import ipdl
from hypergumbo_lang_common.ipdl import IpdlFile, analyze_ipdl, parse_ipdl

VAULT = """\
/* A comment; with punctuation { */
include protocol PBackground;
include protocol PVaultOp;
include VaultTypes;
include "mozilla/dom/VaultUtils.h";

using struct nsID from "nsID.h";
using mozilla::TimeDuration from "mozilla/TimeStamp.h";
[RefCounted] using class nsIURI from "nsIURI.h";

namespace mozilla {
namespace dom {

// The vault, parent: on the main process.
[ManualDealloc, ChildImpl=virtual, ParentImpl="mozilla::dom::VaultHost"]
sync protocol PVault
{
  manager PBackground or PBoundKey;
  manages PVaultOp;

parent:
  async PVaultOp(nsID aId, nullable nsIURI aUri);
#if defined(XP_WIN) && \\
    !defined(OTHER)
  [Priority=high] nested(upto inside_cpow) sync Open(nsCString[] aKeys, bool? aNow)
      returns (nsresult rv, Endpoint<PVaultChild> aEnd);
#endif

child:
  async Expired(TimeDuration aAfter) compress;

both:
  async __delete__();
};

} // namespace dom
} // namespace mozilla
"""

TYPES = """\
namespace mozilla::dom {
[Comparable] struct VaultKey { nsString name; uint8_t[] data; };
struct Empty
{};
union VaultResult { void_t; VaultKey; nsresult; };
}
"""


def _tree(root: Path, files: dict[str, str]) -> AnalysisResult:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return analyze_ipdl(root)


def _by_name(result: AnalysisResult) -> dict[str, Symbol]:
    return {s.name: s for s in result.symbols}


def test_a_protocol_its_messages_and_their_receiving_sides(tmp_path: Path) -> None:
    symbols = _by_name(_tree(tmp_path, {"dom/PVault.ipdl": VAULT}))

    vault = symbols["PVault"]
    assert (vault.kind, vault.language, vault.qualified_name) == (
        "protocol", "ipdl", "mozilla::dom::PVault",
    )
    # The declaration's own lines: not the attribute line above it.
    assert VAULT.splitlines()[vault.span.start_line - 1] == "sync protocol PVault"
    assert vault.meta["idl"] == {
        "managers": ["PBackground", "PBoundKey"], "manages": ["PVaultOp"],
        "parent_impl": "mozilla::dom::VaultHost", "child_impl": "virtual",
    }

    messages = {n.partition("::")[2]: s for n, s in symbols.items() if s.kind == "method"}
    assert {n: s.meta["idl"]["received_by"] for n, s in messages.items()} == {
        "PVaultOp": ["parent"], "Open": ["parent"], "Expired": ["child"],
        "__delete__": ["parent", "child"],
    }
    op = messages["PVaultOp"]
    assert op.meta["idl"]["constructs"] == "PVaultOp"
    assert op.signature == "(nsID aId, nsIURI aUri)"
    # The C++ types come from the ``using`` lines; a refcounted one is
    # serialized through a pointer.
    assert op.meta["idl"]["cpp_types"] == ["nsID", "nsIURI*"]
    assert messages["Expired"].meta["idl"]["cpp_types"] == ["mozilla::TimeDuration"]
    assert "constructs" not in messages["Open"].meta["idl"]


def test_modifiers_returns_and_conditional_messages_are_read(tmp_path: Path) -> None:
    open_ = _by_name(_tree(tmp_path, {"PVault.ipdl": VAULT}))["PVault::Open"]
    assert open_.meta["idl"]["sync"] == "sync"
    assert open_.meta["idl"]["returns"] == ["nsresult", "Endpoint<PVaultChild>"]
    assert open_.signature == (
        "(nsCString[] aKeys, bool? aNow) returns (nsresult rv, Endpoint<PVaultChild> aEnd)"
    )
    assert [p["type"] for p in open_.meta["parameters"]] == ["nsCString[]", "bool?"]
    # ``T[]`` and ``T?`` are not serialized by ``ParamTraits<T>``.
    assert open_.meta["idl"]["cpp_types"] == ["nsresult", "Endpoint<PVaultChild>"]


def test_the_generated_base_classes_are_cpp_classes_at_the_protocol(tmp_path: Path) -> None:
    symbols = _by_name(_tree(tmp_path, {"PVault.ipdl": VAULT}))
    for side in ("Parent", "Child"):
        base = symbols[f"PVault{side}"]
        assert (base.kind, base.language) == ("class", "cpp")
        assert base.qualified_name == f"mozilla::dom::PVault{side}"
        assert base.meta == {"generated_from": "mozilla::dom::PVault"}
        assert base.span.start_line == symbols["PVault"].span.start_line
        assert base.stable_id


def test_structs_and_unions(tmp_path: Path) -> None:
    symbols = _by_name(_tree(tmp_path, {"VaultTypes.ipdlh": TYPES}))
    assert {(s.kind, s.qualified_name, s.signature) for s in symbols.values()} == {
        ("struct", "mozilla::dom::VaultKey", "(nsString name, uint8_t[] data)"),
        ("struct", "mozilla::dom::Empty", "()"),
        ("union", "mozilla::dom::VaultResult", "(void_t, VaultKey, nsresult)"),
    }


def test_includes_bind_beside_then_to_the_only_file_of_the_name(tmp_path: Path) -> None:
    result = _tree(tmp_path, {
        "dom/PVault.ipdl": VAULT,
        "dom/PVaultOp.ipdl": "protocol PVaultOp { manager PVault; child: async __delete__(); };",
        "other/PVaultOp.ipdl": "protocol PVaultOp { };",
        "types/VaultTypes.ipdlh": TYPES,
        "a/PBackground.ipdl": "", "b/PBackground.ipdl": "",
    })
    imports = [e for e in result.edges if e.edge_type == "imports"]
    assert {e.line: (e.dst, e.is_resolved) for e in imports} == {
        # Two files of the name and neither beside: not a guess.
        2: ("ipdl:PBackground.ipdl:0-0:module:module", False),
        3: (make_file_id("ipdl", "dom/PVaultOp.ipdl"), True),
        4: (make_file_id("ipdl", "types/VaultTypes.ipdlh"), True),
        5: ("ipdl:mozilla/dom/VaultUtils.h:0-0:module:module", False),
    }
    contains = [e for e in result.edges if e.edge_type == "contains"]
    assert len(contains) == 5


def test_an_unknown_statement_costs_itself_and_not_the_file() -> None:
    parsed = parse_ipdl("""
        future thing { async Not(); };
        using from;
        protocol PA {
          [Attr] newkeyword stuff;
          async = 3;
        parent:
          async One();
          async Two(int a) tainted
        }
        protocol PB { child: async Three(); }
        }
    """)
    assert [(b.name, [m.name for m in b.messages]) for b in parsed.blocks] == [
        ("PA", ["One", "Two"]), ("PB", ["Three"]),
    ]
    assert parsed.cpp_types == {}


def test_a_truncated_file_ends_quietly() -> None:
    assert parse_ipdl("[A]").blocks == []
    assert parse_ipdl("protocol PA { [B]").blocks[0].messages == []
    assert [m.name for m in parse_ipdl("protocol PA { parent: async One(int").blocks[0].messages] == ["One"]
    assert parse_ipdl("nested(upto x) sync").blocks == []


def test_a_parameters_attributes_are_not_its_type(tmp_path: Path) -> None:
    symbols = _by_name(_tree(tmp_path, {"PA.ipdl": (
        "struct S { [NoTaint=passback] uint32_t id; };"
        "protocol PA { parent: async Go([NoTaint=allvalid] int32_t aX, [A] [B] nsID[] aIds)"
        " returns ([C] bool ok); };"
    )}))
    go = symbols["PA::Go"]
    assert go.signature.startswith("(int32_t aX, nsID[] aIds)")
    assert [p["type"] for p in go.meta["parameters"]] == ["int32_t", "nsID[]"]
    assert (go.meta["idl"]["returns"], go.meta["idl"]["cpp_types"]) == (["bool"], ["int32_t", "bool"])


def test_a_message_keeps_that_its_sender_is_not_trusted(tmp_path: Path) -> None:
    symbols = _by_name(_tree(tmp_path, {"PA.ipdl": (
        "protocol PA { parent: [Tainted, Compress] async New(); tainted async Old(); async Plain(); };"
    )}))
    assert [symbols[f"PA::{n}"].meta.get("access_attributes") for n in ("New", "Old", "Plain")] == [
        ["Tainted"], ["tainted"], None,
    ]


def test_a_file_the_parser_raises_on_is_recorded_and_the_rest_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def parse(source: str) -> IpdlFile:
        if "PBad" in source:
            raise IndexError("no token")
        return parse_ipdl(source)

    monkeypatch.setattr(ipdl, "parse_ipdl", parse)
    result = _tree(tmp_path, {
        "PA.ipdl": "protocol PA { parent: async Go(); };", "PBad.ipdl": "protocol PBad {};",
    })
    assert "PA::Go" in _by_name(result) and "PBad" not in _by_name(result)
    (failed,) = result.run.failed_files
    assert failed["path"] == "PBad.ipdl"
    assert failed["reason"].startswith("analysis_error: file: IndexError: no token at ")


def test_a_file_with_nothing_in_it_says_so(tmp_path: Path) -> None:
    result = _tree(tmp_path, {"PNone.ipdl": "// nothing yet\n"})
    assert result.symbols == [] and result.edges == []
    assert result.run.files_analyzed == 1
    assert result.run.silence_reason == "no_candidate_construct"


def test_tokens_keep_their_place_and_drop_comments() -> None:
    tokens = tokenize('a /* x\n y */ "s;" // z\n  #if B \\\n C\n  d::e ...')
    assert [(t.text, t.line, t.col) for t in tokens] == [
        ("a", 1, 0), ('"s;"', 2, 6), ("d", 5, 2), ("::", 5, 3), ("e", 5, 5), ("...", 5, 7),
    ]


def test_an_unclosed_string_is_one_token_to_the_end_of_its_line() -> None:
    # Each escaped quote of an unclosed string must not start a scan of the
    # rest of the line again: the string is one token, read once.
    escaped = '"' + '\\"' * 2000
    tokens = tokenize(f'{escaped}\nnext "a\\\nb')
    assert [(t.text, t.line) for t in tokens] == [
        (escaped, 1), ("next", 2), ('"a\\\nb', 2),
    ]


def test_token_reader_groups_names_and_joins() -> None:
    assert [joined(p) for p in split_at_commas(tokenize("unsigned  long a, map<b, c> d"))] == [
        "unsigned long a", "map<b,c>d",
    ]
    reader = TokenReader(tokenize("::a::b = ((x) y) z"))
    assert reader.qualified_name() == "::a::b"
    assert reader.word() is None and not reader.take("+") and reader.take("=")
    assert joined(reader.group()) == "(x)y"
    assert joined(reader.until(";")) == "z"
    assert reader.peek() == "" and not reader.more
