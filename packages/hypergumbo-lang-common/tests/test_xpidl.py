# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/xpidl.py
"""The XPIDL analyzer reads XPCOM interfaces and the C++ their header declares."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from hypergumbo_core.analyze.base import AnalysisResult, make_file_id
from hypergumbo_core.ir import Symbol
from hypergumbo_lang_common import xpidl
from hypergumbo_lang_common.xpidl import XpidlInterface, analyze_xpidl, is_xpidl, parse_xpidl

VAULT = """\
#include "nsISupports.idl"
#include "nsIElsewhere.idl"

%{C++
#include "Vault.h"   // not an .idl; interface nsINot : nsISupports { };
%}

interface nsIForward;
[ptr] native JSContext(JSContext);
typedef unsigned long VaultId;

/** The vault. */
[scriptable, builtinclass, uuid(3aba9617-10e2-4839-83ae-2e6fc4df428b)]
interface nsIVault : nsISupports
{
  const uint32_t OPEN = 1;
  cenum Mode : 8 { kOpen = 1, kShut = 2, };

  readonly attribute unsigned long long size;
  [binaryname(LabelMoz), implicit_jscontext] attribute AString label;
  [notxpcom] readonly attribute boolean quick;

  void open(in AString aName, [optional] in nsIForward aWhere)
      raises (NS_ERROR_FAILURE);
  [implicit_jscontext, optional_argc] Array<nsIVault> list(in VaultId aId, out long aCount);
  [notxpcom, nostdcall] size_t measure();
%{C++
  inline bool Quick() { return true; }
%}
};
"""
ROOT = """\
[scriptable, uuid(00000000-0000-0000-c000-000000000046)]
interface nsISupports {
  [noscript, notxpcom] uint32_t AddRef();
};
"""


def _tree(root: Path, files: dict[str, str]) -> AnalysisResult:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return analyze_xpidl(root)


def _idl(result: AnalysisResult) -> dict[str, Symbol]:
    return {s.name: s for s in result.symbols if s.language == "xpidl"}


def test_interfaces_members_and_the_generated_class(tmp_path: Path) -> None:
    result = _tree(tmp_path, {"x/nsIVault.idl": VAULT, "x/nsISupports.idl": ROOT})
    symbols = _idl(result)
    vault = symbols["nsIVault"]
    assert (vault.kind, vault.meta) == ("interface", {"base_classes": ["nsISupports"]})
    assert VAULT.splitlines()[vault.span.start_line - 1] == "interface nsIVault : nsISupports"
    assert VAULT.splitlines()[vault.span.end_line - 1] == "};"
    assert not symbols["nsISupports"].meta
    generated = {s.name: s for s in result.symbols if s.language == "cpp"}
    assert generated["nsIVault"].kind == "class"
    assert generated["nsIVault"].meta == {
        "base_classes": ["nsISupports"], "generated_from": "nsIVault",
    }
    assert set(generated) == {"nsIVault", "nsISupports"}
    assert [(s.kind, n, s.signature) for n, s in symbols.items() if n.startswith("nsIVault.")] == [
        ("attribute", "nsIVault.size", "readonly unsigned long long"),
        ("attribute", "nsIVault.label", "AString"),
        ("attribute", "nsIVault.quick", "readonly boolean"),
        ("method", "nsIVault.open", "(in AString aName, in nsIForward aWhere) void"),
        ("method", "nsIVault.list", "(in VaultId aId, out long aCount) Array<nsIVault>"),
        ("method", "nsIVault.measure", "() size_t"),
    ]


def test_the_cpp_methods_and_their_parameter_counts(tmp_path: Path) -> None:
    symbols = _idl(_tree(tmp_path, {"nsIVault.idl": VAULT}))
    assert {
        n.partition(".")[2]: (s.meta["idl"]["calls"], s.meta["idl"]["argument_counts"])
        for n, s in symbols.items() if "." in n
    } == {
        "size": ([["GetSize"]], [1]),
        "label": ([["GetLabelMoz"], ["SetLabelMoz"]], [2, 2]),
        "quick": ([["GetQuick"]], [0]),
        "open": ([["Open"]], [2]),
        "list": ([["List"]], [5]),  # two, the context, the count, the result
        "measure": ([["Measure"]], [0]),
    }


def test_includes(tmp_path: Path) -> None:
    result = _tree(tmp_path, {"a/nsIVault.idl": VAULT, "b/nsISupports.idl": ROOT})
    assert [(e.line, e.dst, e.is_resolved) for e in result.edges if e.edge_type == "imports"] == [
        (1, make_file_id("xpidl", "b/nsISupports.idl"), True),
        (2, "xpidl:nsIElsewhere.idl:0-0:module:module", False),
    ]


def test_include_lines_are_counted_on_from_the_last_include(tmp_path: Path) -> None:
    text = '\n#include "nsIA.idl"\n\n\n#include "nsIB.idl"\n#include "nsIC.idl"\n' + VAULT
    result = _tree(tmp_path, {"nsIX.idl": text})
    assert [e.line for e in result.edges if e.edge_type == "imports"] == [2, 5, 6, 7, 8]


@pytest.mark.parametrize(("text", "expected"), [
    (VAULT, True),
    ("%{ C++\n#define X\n%}\n", True),
    ('import "oaidl.idl";\n[object, uuid(1234)]\ninterface IFoo : IUnknown { };\n', False),
    ("[uuid(1234)]\ninterface IFoo : IUnknown { HRESULT Go([in] int x); };\n", False),
    ("[Exposed=Window] interface Foo { undefined go(); };\n", False),
    ("[object, uuid(1), pointer_default(unique)]\ninterface ISimple : IUnknown { long Go(long x); };", False),
    ("[uuid(1), object]\ninterface ISimple { long Go([in] long x); };", False),
    ('[ uuid("60a1"), version(1.0) ]\ninterface rpcecho { void Add([in] long x); };', False),
    # What a comment or a C++ block says is not the file's language.
    (VAULT + "/* as in COM: [object, version(1)] returns HRESULT */", True),
    (VAULT + "%{C++\n#ifdef XP_WIN\nHRESULT Init();\n#endif\n%}", True),
    (VAULT + "// see [object]\n", True),
])
def test_which_idl_files_are_xpidl(tmp_path: Path, text: str, expected: bool) -> None:
    assert is_xpidl(text) is expected
    result = _tree(tmp_path, {"Foo.idl": text})
    assert result.run.files_analyzed == int(expected)


def test_the_dialect_check_is_linear() -> None:
    started = time.monotonic()
    assert is_xpidl("[uuid(1)]" + "\n" * 200_000 + "interface nsIFoo {};")
    assert time.monotonic() - started < 5


def test_a_file_the_parser_raises_on_is_recorded_and_the_rest_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def parse(source: str) -> list[XpidlInterface]:
        if "nsIBad" in source:
            raise IndexError("no token")
        return parse_xpidl(source)

    monkeypatch.setattr(xpidl, "parse_xpidl", parse)
    result = _tree(tmp_path, {
        "nsIVault.idl": VAULT, "nsIBad.idl": "[uuid(1)] interface nsIBad { };",
    })
    assert "nsIVault" in {s.name for s in result.symbols}
    (failed,) = result.run.failed_files
    assert failed["path"] == "nsIBad.idl"
    assert failed["reason"].startswith("analysis_error: file: IndexError: no token at ")


def test_unknown_and_truncated_text_costs_itself() -> None:
    parsed = parse_xpidl("""
        webidl Element;
        interface nsIOne : nsISupports {
          nonsense;
          attribute long;
          void go(in long a, );
          [noscript]
        };
        interface nsINoBody : nsISupports ;
        %{C++
    """)
    assert [(i.name, i.base, [m.name for m in i.members]) for i in parsed] == [
        ("nsIOne", "nsISupports", ["go"]),
    ]
    assert parse_xpidl("[scriptable]") == []
