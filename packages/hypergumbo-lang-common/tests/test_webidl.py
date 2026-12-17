# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/webidl.py
"""The WebIDL analyzer reads members and the C++ names Gecko's bindings give them."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.ir import Symbol
from hypergumbo_lang_common import webidl
from hypergumbo_lang_common.webidl import analyze_webidl, parse_webidl, read_bindings_conf

VAULT = """\
// The vault; interface Not { };
typedef (Key or USVString) KeyInfo;
enum VaultMode { "open", "shut" };
interface nsIForward;

[Exposed=(Window,Worker), Func="Vault::Enabled"]
interface Vault : EventTarget {
  const unsigned short OPEN = 1;
  [Throws, ChromeOnly]
  constructor(VaultMode mode, optional DOMString? name = null);

  [NewObject]
  Promise<Key> match(KeyInfo key, optional VaultOptions options = {});
  [BinaryName="removeKey"] undefined delete(sequence<KeyInfo> keys, long long... rest);
  static boolean supports(DOMString type);
  readonly attribute unsigned long long size;
  [Throws] attribute boolean locked;
  attribute DOMString? label;
  iterable<DOMString, Key>;
  stringifier;
};

partial interface Vault { readonly attribute Key _last; };

dictionary VaultOptions : BaseOptions {
  required unsigned long ttl;
  boolean ignoreCase = false;
};
"""
CONF = """\
import buildconfig
DOMInterfaces = {
    'Vault': {'nativeType': 'mozilla::vault::DOMVault', 'headerFile': 'Vault.h'},
    'Plain': {'concrete': True},
    'Made': {'nativeType': PREFIX + 'Made'},
    **OTHERS,
}
if buildconfig.substs.get("X", False):
    DOMInterfaces.update({'Late': {'nativeType': 'LateImpl'}})
others.update({'Wrong': {'nativeType': 'WrongImpl'}})
DOMInterfaces.update()
Other = {'Wrong': {'nativeType': 'WrongImpl'}}
"""


def _tree(root: Path, files: dict[str, str]) -> AnalysisResult:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return analyze_webidl(root)


def _by_name(result: AnalysisResult) -> dict[str, Symbol]:
    return {s.name: s for s in result.symbols}


def _calls(text: str, *names: str, root: Path) -> list[list[list[str]]]:
    symbols = _by_name(_tree(root, {"A.webidl": text}))
    return [symbols[name].meta["idl"]["calls"] for name in names]


def test_declarations_and_members(tmp_path: Path) -> None:
    result = _tree(tmp_path, {"dom/Vault.webidl": VAULT})
    assert [(s.kind, s.name) for s in result.symbols] == [
        ("enum", "VaultMode"), ("interface", "Vault"), ("constructor", "Vault.constructor"),
        ("method", "Vault.match"), ("method", "Vault.delete"), ("method", "Vault.supports"),
        ("attribute", "Vault.size"), ("attribute", "Vault.locked"), ("attribute", "Vault.label"),
        ("method", "Vault.stringifier"), ("interface", "Vault"), ("attribute", "Vault.last"),
        ("struct", "VaultOptions"),
    ]
    symbols = _by_name(result)
    match = symbols["Vault.match"]
    assert VAULT.splitlines()[match.span.start_line - 1].strip().startswith("Promise<Key> match(")
    assert match.signature == (
        "(KeyInfo key, optional VaultOptions options) Promise<Key>"
    )
    assert symbols["Vault.delete"].signature == (
        "(sequence<KeyInfo> keys, long long... rest) undefined"
    )
    assert symbols["Vault.size"].signature == "readonly unsigned long long"
    assert symbols["VaultOptions"].signature == "{unsigned long ttl, boolean ignoreCase}"
    assert symbols["VaultMode"].signature == '{"open", "shut"}'
    assert symbols["Vault.supports"].modifiers == ["static"] and not match.modifiers
    assert len([e for e in result.edges if e.edge_type == "contains"]) == 9


def test_a_base_is_the_one_whole_declaration(tmp_path: Path) -> None:
    result = _tree(tmp_path, {
        "a/Target.webidl": "interface Target {}; dictionary Init {};",
        "b/More.webidl": "partial interface Target { undefined go(); };"
                         "interface Child : Target {}; dictionary ChildInit : Init {};"
                         "interface Lost : Nowhere {}; interface Torn : Twice {};",
        "c/Twice.webidl": "interface Twice {}; ", "d/Twice.webidl": "interface Twice {}; ",
        "t/test/T.webidl": "interface Target {}; interface Own : Target {}; interface P : Child {};",
    })
    by_id = {s.id: s for s in result.symbols}
    assert {
        (by_id[e.src].name, by_id[e.dst].name, by_id[e.dst].path)
        for e in result.edges if e.edge_type == "extends"
    } == {
        ("Child", "Target", "a/Target.webidl"), ("ChildInit", "Init", "a/Target.webidl"),
        ("Own", "Target", "t/test/T.webidl"), ("P", "Child", "b/More.webidl"),
    }


def test_the_cpp_names_of_members(tmp_path: Path) -> None:
    symbols = _by_name(_tree(tmp_path, {"Vault.webidl": VAULT}))
    assert {n.partition(".")[2]: s.meta["idl"]["calls"] for n, s in symbols.items() if "." in n} == {
        "constructor": [["Constructor"]], "match": [["Match"]], "delete": [["RemoveKey"]],
        "supports": [["Supports"]], "size": [["Size"]],
        "locked": [["GetLocked"], ["SetLocked"]],  # it can throw
        "label": [["GetLabel"], ["SetLabel"]],  # it can be null
        "stringifier": [["Stringify"]],
        "last": [["Last", "GetLast"]],  # no file declares Key
    }
    assert symbols["Vault.match"].meta["idl"]["arg_types"] == ["(Key or USVString)", "VaultOptions"]
    assert symbols["Vault.supports"].meta["idl"]["static"] is True
    assert symbols["Vault.match"].meta["idl"]["static"] is False


def test_a_getter_is_named_by_how_its_type_comes_back(tmp_path: Path) -> None:
    calls = _calls("""
        interface Node {};
        typedef DOMString Text;
        typedef Text Label;
        typedef Loop Loop;
        dictionary Box { long x; };
        callback Handler = undefined (Event e);
        interface A {
          readonly attribute Node node;
          readonly attribute Label label;
          readonly attribute Box box;
          readonly attribute (Node or long) either;
          readonly attribute sequence<Node> nodes;
          readonly attribute Promise<Node> ready;
          readonly attribute Loop loop;
          [GetterThrows] readonly attribute long length;
          [CanOOM] readonly attribute long area;
          [GetterCanOOM] attribute long depth;
          [BinaryName="A::CountForBindings"] readonly attribute long count;
        };
    """, "A.node", "A.label", "A.box", "A.either", "A.nodes", "A.ready", "A.loop",
        "A.length", "A.area", "A.count", root=tmp_path)
    assert [names for (names,) in calls] == [
        ["Node"], ["GetLabel"], ["GetBox"], ["GetEither"], ["GetNodes"], ["Ready"],
        ["Loop", "GetLoop"], ["GetLength"], ["GetArea"], ["CountForBindings"],
    ]


def test_a_test_file_does_not_rename_a_production_member(tmp_path: Path) -> None:
    # Typedefs and declarations of test files, read before (``aa/``) or after
    # (``zz/``) the production file, say nothing of a production member; a
    # test file reads its own first, then production's.
    symbols = _by_name(_tree(tmp_path, {
        "aa/tests/A.webidl": "dictionary Box { long x; };"
                             "interface TA { readonly attribute Box box; };",
        "dom/webidl/Thing.webidl": "typedef DOMString Label; interface Box {};"
                                   "interface Thing { readonly attribute Label label;"
                                   " readonly attribute Box box; };",
        "zz/tests/Z.webidl": "typedef long Label;"
                             "interface TZ { readonly attribute Label label;"
                             " readonly attribute Box box; };",
    }))
    facts = {
        name: (s.meta["idl"]["calls"], s.meta["idl"]["arg_types"], s.meta["idl"]["results"])
        for name, s in symbols.items() if s.kind == "attribute"
    }
    assert facts == {
        "Thing.label": ([["GetLabel"]], ["DOMString"], ["out"]),
        "Thing.box": ([["Box"]], ["Box"], ["value"]),
        "TA.box": ([["GetBox"]], ["Box"], ["out"]),
        "TZ.label": ([["Label"]], ["long"], ["value"]),
        "TZ.box": ([["Box"]], ["Box"], ["value"]),
    }


def test_a_binary_name_with_no_name_in_it_is_the_members_own(tmp_path: Path) -> None:
    # ``Foo::`` names no method; the member keeps its own name, and the file
    # its other members.
    result = _tree(tmp_path, {"A.webidl": """
        interface A {
          undefined ok();
          [BinaryName="Foo::"] undefined bar();
        };
    """})
    assert result.run.files_skipped == 0
    symbols = _by_name(result)
    assert symbols["A.bar"].meta["idl"]["calls"] == [["Bar"]]
    assert symbols["A.ok"].meta["idl"]["calls"] == [["Ok"]]


@pytest.mark.parametrize(("member", "results"), [
    ("attribute long f", ["value", "value"]), ("readonly attribute DOMString? f", ["out"]),
    ("attribute Box? f", ["out", "value"]), ("readonly attribute Node? f", ["value"]),
    ("readonly attribute Elsewhere f", ["unknown"]), ("readonly attribute object f", ["unknown"]),
    ("sequence<Node> f()", ["out"]), ("(Node or long) f()", ["out"]), ("undefined f()", ["value"]),
    ("Promise<DOMString> f()", ["value"]), ("stringifier", ["out"]), ("constructor()", ["value"]),
    ("[HTMLConstructor] constructor()", []),
])
def test_how_a_result_comes_back(tmp_path: Path, member: str, results: list[str]) -> None:
    symbols = _tree(tmp_path, {
        "A.webidl": "interface Node {}; dictionary Box { long x; }; interface A { %s; };" % member,
    }).symbols
    assert next(s for s in symbols if s.name.startswith("A.")).meta["idl"]["results"] == results


@pytest.mark.parametrize("word", ["interface", "dictionary", "enum", "namespace", "interface mixin"])
def test_a_file_that_ends_after_a_keyword_costs_nothing(tmp_path: Path, word: str) -> None:
    result = _tree(tmp_path, {"A.webidl": "interface A { undefined f(); };", "B.webidl": word})
    assert {s.name for s in result.symbols} == {"A", "A.f"}
    assert (result.run.files_analyzed, result.run.failed_files) == (2, [])


def test_a_file_the_analyzer_raises_on_is_recorded_and_the_rest_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Text no rule foresaw, stood for by an emitter that raises on one file.
    declaration = webidl._FileEmitter.declaration

    def raising(self: webidl._FileEmitter, found: webidl.IdlDeclaration) -> None:
        if found.name == "B":
            raise IndexError("string index out of range")
        declaration(self, found)

    monkeypatch.setattr(webidl._FileEmitter, "declaration", raising)
    result = _tree(tmp_path, {
        "A.webidl": "interface A { undefined f(); };",
        "B.webidl": "interface B { undefined f(); };",
    })
    assert {s.name for s in result.symbols} == {"A", "A.f"}
    (failed,) = result.run.failed_files
    assert failed["path"] == "B.webidl"
    assert failed["reason"].startswith("analysis_error: file: IndexError: string index out of range at ")
    assert (result.run.files_analyzed, result.run.files_skipped) == (1, 1)


def _access(result: AnalysisResult) -> dict[str, list[str]]:
    return {
        f"{s.name}@{s.span.start_line}": s.meta["access_attributes"] for s in result.symbols
        if "access_attributes" in (s.meta or {})
    }


def test_the_attributes_that_say_who_may_call(tmp_path: Path) -> None:
    result = _tree(tmp_path, {"A.webidl": """\
[SecureContext, Exposed=(Window,Worker), Pref="dom.a.enabled", ChromeOnly]
interface A {
  undefined plain();
  [ChromeOnly, Throws, Pref="dom.a.own", Func="A::Allowed", Exposed=Window] undefined own();
  [NeedsCallerType, GetterNeedsSubjectPrincipal, NeedsSubjectPrincipal=NonSystem] attribute long x;
};
partial interface A {
  undefined more();
};
[Exposed=Worker]
partial interface A {
  undefined worker();
};
interface B { undefined open(); };
""", "B.webidl": "[SecureContext] partial interface B { undefined late(); };"})
    assert _access(result) == {
        "A@2": ["SecureContext", "Exposed=(Window,Worker)", 'Pref="dom.a.enabled"', "ChromeOnly"],
        # An interface hands its members [SecureContext] and [Exposed], not
        # the conditions on the interface itself.
        "A.plain@3": ["SecureContext", "Exposed=(Window,Worker)"],
        "A.own@4": ["ChromeOnly", 'Pref="dom.a.own"', 'Func="A::Allowed"', "Exposed=Window",
                    "SecureContext"],
        "A.x@5": ["NeedsCallerType", "GetterNeedsSubjectPrincipal",
                  "NeedsSubjectPrincipal=NonSystem", "SecureContext", "Exposed=(Window,Worker)"],
        # A partial's members take what it does not say from the whole one.
        "A.more@8": ["SecureContext", "Exposed=(Window,Worker)"],
        "A@11": ["Exposed=Worker"], "A.worker@12": ["Exposed=Worker", "SecureContext"],
        "B@1": ["SecureContext"], "B.late@1": ["SecureContext"],
    }


def test_special_operations_and_constructors(tmp_path: Path) -> None:
    symbols = _tree(tmp_path, {"A.webidl": """
        interface A {
          [HTMLConstructor] constructor();
          getter Node? item(unsigned long index);
          getter Node (unsigned long index);
          setter undefined (DOMString name, Node value);
          deleter undefined ();
          legacycaller undefined ();
          stringifier DOMString ();
          stringifier attribute DOMString href;
          inherit readonly attribute long x;
          async_iterable<A>;
          readonly maplike<DOMString, A>;
          undefined;
          attribute;
        };
    """}).symbols
    assert [(s.name, s.meta["idl"]["calls"]) for s in symbols if "." in s.name] == [
        ("A.constructor", []), ("A.item", [["Item"]]), ("A.getter", [["IndexedGetter"]]),
        ("A.setter", [["NamedSetter"]]), ("A.deleter", [["NamedDeleter"]]),
        ("A.legacycaller", [["LegacyCall"]]), ("A.stringifier", [["Stringify"]]),
        ("A.href", [["GetHref"], ["SetHref"]]), ("A.x", [["X"]]),
    ]


@pytest.mark.parametrize(("text", "expected"), [
    ("interface Vault {};", ["mozilla::vault::DOMVault"]),
    ("interface Plain {};", ["mozilla::dom::Plain"]),
    ("interface Late {};", ["LateImpl"]),
    ("interface Wrong {};", ["mozilla::dom::Wrong"]),
    ("namespace Tools { undefined go(); };", ["mozilla::dom::Tools"]),
    # The native type is an expression: not known.
    ("interface Made {};", []),
    # Neither has a C++ class of its own.
    ("callback interface Listener { undefined go(); };", []),
    ('[JSImplementation="@mozilla.org/x;1"] interface InScript {};', []),
    ("interface mixin Shared {}; Vault includes Shared; Plain includes Shared;",
     ["mozilla::vault::DOMVault", "mozilla::dom::Plain"]),
])
def test_the_native_class_of_a_container(tmp_path: Path, text: str, expected: list[str]) -> None:
    result = _tree(tmp_path, {"dom/A.webidl": text, "dom/Bindings.conf": CONF})
    assert result.symbols[0].meta["idl"] == {"native_types": expected, "partial": False}


def test_a_name_declared_twice_has_no_native_class_but_a_test_copy_is_no_rival(
    tmp_path: Path,
) -> None:
    result = _tree(tmp_path, {
        "a/Twice.webidl": "interface Twice {}; interface Once {}; partial interface Once {};",
        "b/Twice.webidl": "interface Twice {};",
        "dom/test/Once.webidl": "interface Once {};",
    })
    assert {(s.name, bool(s.meta["idl"]["native_types"])) for s in result.symbols} == {
        ("Twice", False), ("Once", True),
    }


def test_a_namespace_operation_is_static(tmp_path: Path) -> None:
    symbols = _by_name(_tree(tmp_path, {"A.webidl": "namespace T { undefined go(any x); };"}))
    assert symbols["T"].kind == "namespace"
    assert symbols["T.go"].meta["idl"]["static"] is True


def test_bindings_conf_is_read_and_not_run(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    assert read_bindings_conf(f"open({str(marker)!r}, 'w')\n" + CONF) == {
        "Vault": "mozilla::vault::DOMVault", "Made": None, "Late": "LateImpl",
    }
    assert not marker.exists()
    assert read_bindings_conf("server { listen 80; }") == {}


def test_unknown_and_truncated_text_costs_itself() -> None:
    parsed = parse_webidl("""
        newthing Foo { undefined go(); };
        interface A : ;
        interface B { undefined go() };
        interface C { [X]
    """)
    assert [(d.name, len(d.members)) for d in parsed.declarations] == [("B", 1), ("C", 0)]
    assert parse_webidl("[A]").declarations == []
    assert parse_webidl("typedef long ;").typedefs == {}


def test_a_file_with_nothing_in_it_says_so(tmp_path: Path) -> None:
    result = _tree(tmp_path, {"A.webidl": "// later\n"})
    assert result.run.files_analyzed == 1
    assert result.run.silence_reason == "no_candidate_construct"
