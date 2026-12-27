# SPDX-License-Identifier: AGPL-3.0-or-later
"""A receiver typed through a community library signature is disclosed.

ADR-0061 ruling 2: a community row may add a finding and never makes a
verdict cleaner. A ``library_signatures`` row that types a receiver does
both: the catalogue can be asked what the calls on that receiver do, and
those calls leave the untyped-receiver disclosures that qualify a clean
verdict. The filed case::

    import copy

    def main(handle):
        out = copy.copy(handle)
        out.write('x')

"writes nothing to the file system" reads ``confirmed`` with caveats
(exit 3: the receiver ``out`` is untyped). With ``copy.copy: io.StringIO``
in a community file it read a bare ``confirmed`` (exit 0), though the object
copied may be an open file. The row still types the receiver; the verdict
now carries ``community_typed_receiver``.

What is held here:

- the loader's map of types that rest on community rows
  (``community_result_types``): which rows count, and the chain through
  rows of other tiers;
- the count over call edges (``community_typed_receiver_scope``), with the
  shape each analyzer gives a typed receiver's target, taken from a real run
  of that analyzer for python, go, java, kotlin, rust, swift and objc;
- the verdict through the command, on both arms, against the same rows as
  the user's own file (no caveat) and against no file;
- that the caveat can stay away: a community file whose type no call uses
  leaves a bare ``confirmed``;
- that the sentence prints no word of the community file.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core import library_signatures
from hypergumbo_core.cli import main
from hypergumbo_core.io_boundary import load_catalog
from hypergumbo_core.library_signatures import community_result_types
from hypergumbo_core.verify_claims import (
    CAVEAT_COMMUNITY_TYPED_RECEIVER,
    CAVEAT_UNKNOWN_RECEIVER_SCOPE,
    _community_typed_receiver_caveat,
    _names_type,
    community_typed_receiver_scope,
)

_COMMUNITY = "provenance: community\n"
_NAME = "00-social--aaaaaaaa--bbbbbbbb.yaml"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty home; the channel directory for library signatures."""
    for name in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    for backend in ("RUST_ANALYZER", "SCIP_PYTHON", "SCIP_TYPESCRIPT", "SCIP_GO", "SCIP_JAVA"):
        monkeypatch.setenv(f"HYPERGUMBO_{backend}", "0")
    channel = tmp_path / "config" / "hypergumbo" / "library_signatures.d"
    channel.mkdir(parents=True)
    _forget()
    yield channel
    _forget()


def _forget() -> None:
    for loader in (library_signatures.load_library_signatures,
                   library_signatures.load_library_member_types,
                   library_signatures.load_library_package_variables,
                   library_signatures.load_library_tuple_returns):
        loader.cache_clear()


def _write(channel: Path, name: str, text: str) -> Path:
    path = channel / name
    path.write_text(text)
    _forget()
    return path


# -- which types rest on a community row ---------------------------------------------

class TestCommunityResultTypes:
    def test_a_community_row_in_the_users_channel_counts(self, home: Path) -> None:
        path = _write(home, _NAME, _COMMUNITY
                      + "language: python\nsignatures:\n  copy.copy: io.StringIO\n")
        assert community_result_types("python")["io.StringIO"] == (path,)

    def test_the_users_own_row_does_not(self, home: Path) -> None:
        _write(home, "mine.yaml", "language: python\nsignatures:\n  copy.copy: zq.Mine\n")
        assert "zq.Mine" not in community_result_types("python")

    def test_a_built_in_row_does_not(self, home: Path) -> None:
        builtin = library_signatures.load_library_signatures("python")
        assert builtin, "reach: python ships rows"
        shipped_community = set(community_result_types("python"))
        vouched = {value for key, (value, origin)
                   in library_signatures._layered("python", "signatures").items()
                   if origin is None}
        assert vouched and not (vouched & shipped_community)

    def test_a_shipped_community_companion_counts(self, home: Path) -> None:
        found = community_result_types("python")
        assert "defusedcsv.csv._ProxyWriter" in found
        assert [p.name for p in found["defusedcsv.csv._ProxyWriter"]] == [
            "python-stdlib-dropins.yaml"]

    def test_a_community_row_for_a_key_already_held_is_not_in_effect(
            self, home: Path) -> None:
        key = next(iter(library_signatures.load_library_signatures("python")))
        _write(home, _NAME, _COMMUNITY
               + f"language: python\nsignatures:\n  {key}: zq.Replaced\n")
        assert "zq.Replaced" not in community_result_types("python")

    def test_the_users_own_row_for_the_same_key_takes_it_back(self, home: Path) -> None:
        _write(home, _NAME, _COMMUNITY
               + "language: python\nsignatures:\n  copy.copy: zq.Theirs\n")
        _write(home, "mine.yaml", "language: python\nsignatures:\n  copy.copy: zq.Mine\n")
        found = community_result_types("python")
        assert "zq.Theirs" not in found and "zq.Mine" not in found

    def test_every_section_counts_and_a_tuple_gives_each_position(
            self, home: Path) -> None:
        path = _write(home, _NAME, _COMMUNITY + (
            "language: python\n"
            "signatures:\n  zz.dial: zq.A\n"
            "package_variables:\n  zz.default: zq.B\n"
            "tuple_returns:\n  zz.pair: zq.C, zq.D\n"
            "member_types:\n  zz.Conn.out: zq.E\n"))
        found = community_result_types("python")
        # No shipped file and no file of the reader's names these types, so
        # each is listed by the token the analyzer is handed in its place.
        tokens = {library_signatures.community_token(f"zq.{letter}") for letter in "ABCDE"}
        assert tokens <= set(found) and not any(t.startswith("zq.") for t in found)
        assert all(found[t] == (path,) for t in tokens)

    def test_a_type_reached_from_one_through_another_row_counts(
            self, home: Path) -> None:
        """``zz.dial`` gives ``zq.A`` (community); the user's own rows say
        ``zq.A.stream`` gives ``zq.S`` and ``zq.S.inner`` gives ``zq.T``. A
        receiver typed ``zq.T`` rests on the community row."""
        theirs = _write(home, _NAME, _COMMUNITY
                        + "language: python\nsignatures:\n  zz.dial: zq.A\n")
        _write(home, "mine.yaml", (
            "language: python\n"
            "signatures:\n  zq.A.stream: zq.S\n  zq.Aside.stream: zq.No\n"
            "member_types:\n  zq.S.inner: zq.T\n"))
        found = community_result_types("python")
        assert found["zq.S"] == found["zq.T"] == (theirs,)
        # ``zq.Aside`` only begins with the letters of ``zq.A``.
        assert "zq.No" not in found

    def test_a_rust_owner_is_followed_through_its_path_separator(
            self, home: Path) -> None:
        _write(home, _NAME, _COMMUNITY
               + "language: rust\nsignatures:\n  zz::open: zq::Conn\n")
        _write(home, "mine.yaml",
               "language: rust\nsignatures:\n  zq::Conn::dial: zq::Sock\n")
        assert "zq::Sock" in community_result_types("rust")

    def test_a_child_language_has_its_parents_community_rows(self, home: Path) -> None:
        assert library_signatures.ROW_PARENTS["kotlin"] == "java"
        path = _write(home, _NAME, _COMMUNITY
                      + "language: java\nsignatures:\n  zz.Lib.dial: zq.Conn\n")
        # Listed by its token: the name is replaced for java and so for kotlin.
        token = library_signatures.community_token("zq.Conn")
        assert community_result_types("kotlin")[token] == (path,)
        assert "zq.Conn" not in community_result_types("kotlin")

    def test_a_file_for_another_language_does_not_count(self, home: Path) -> None:
        _write(home, _NAME, _COMMUNITY
               + "language: go\nsignatures:\n  zz.Dial: zq.Conn\n")
        assert "zq.Conn" not in community_result_types("python")

    def test_a_language_with_no_rows_has_none(self, home: Path) -> None:
        assert community_result_types("cobol") == {}

    def test_the_rows_in_effect_are_what_the_loaders_return(self, home: Path) -> None:
        """The refactor's check: the public loaders read the same layers."""
        _write(home, _NAME, _COMMUNITY
               + "language: python\nsignatures:\n  copy.copy: io.StringIO\n")
        assert library_signatures.load_library_signatures("python")["copy.copy"] == (
            "io.StringIO")


# -- the count over call edges ---------------------------------------------------------

def _call(dst: str, *, construct: str = "method", name: str | None = None) -> dict:
    return {"type": "calls", "src": "python:app.py:1-2:main:function", "dst": dst,
            "meta": {"call_construct": construct,
                     "callee_name": name or dst.split(":")[-2]}}


class TestTheCount:
    def test_a_method_call_on_a_community_type_is_counted(self, home: Path) -> None:
        # The second row gives a type spelled like the file of an in-repo
        # target below: a symbol of the repository is never counted for it.
        path = _write(home, _NAME, _COMMUNITY + (
            "language: python\nsignatures:\n  copy.copy: io.StringIO\n"
            "  zz.other: app.py\n"))
        edges = [
            _call("python:io.StringIO:0-0:write:external_symbol"),
            _call("python:io.StringIO:0-0:flush:external_symbol"),
            _call("python:external:0-0:append:external_symbol"),      # untyped
            _call("python:socket.socket:0-0:send:external_symbol"),   # typed, vouched
            _call("python:app.py:5-6:Box.put:method"),                # in the repository
            _call("python:copy:0-0:copy:external_symbol", construct="function"),
        ]
        assert community_typed_receiver_scope(edges, {"python": load_catalog("python")}) == (
            2, 5, ["flush", "write"], [str(path)])

    def test_nothing_is_counted_without_a_community_type(self, home: Path) -> None:
        edges = [_call("python:io.StringIO:0-0:write:external_symbol")]
        assert community_typed_receiver_scope(edges, {"python": load_catalog("python")}) == (
            0, 1, [], [])

    def test_a_language_without_a_catalogue_and_a_non_call_are_skipped(
            self, home: Path) -> None:
        _write(home, _NAME, _COMMUNITY
               + "language: python\nsignatures:\n  copy.copy: io.StringIO\n")
        edges = [
            _call("python:io.StringIO:0-0:write:external_symbol"),
            {"type": "imports", "src": "a", "dst": "python:io.StringIO:0-0:write:external_symbol",
             "meta": {"call_construct": "method"}},
            _call("cobol:io.StringIO:0-0:write:external_symbol"),
            _call("short:id"),
        ]
        sites, total, _names, _files = community_typed_receiver_scope(
            edges, {"python": load_catalog("python")})
        assert (sites, total) == (1, 1)

    @pytest.mark.parametrize("module, types, expected", [
        ("io.StringIO", {"io.StringIO": ()}, "io.StringIO"),
        ("example.com/zz.Conn", {"zz.Conn": ()}, "zz.Conn"),   # go: the import path
        ("example.com/zz.Conn", {"z.Conn": ()}, None),          # a whole package name
        ("zq::Sock", {"zq::Sock": ()}, "zq::Sock"),
        ("external", {"io.StringIO": ()}, None),
        ("io.StringIOx", {"io.StringIO": ()}, None),
    ])
    def test_the_module_slot_is_read_as_each_analyzer_writes_it(
            self, module: str, types: dict, expected: str | None) -> None:
        assert _names_type(module, types) == expected


#: language -> (file, source, community rows, the method called on the typed
#: receiver). In each, the only thing that types the receiver is the row.
_BY_LANGUAGE = {
    "python": ("app.py", "import zz\n\n\ndef main():\n    c = zz.dial()\n    c.push('x')\n",
               "signatures:\n  zz.dial: zq.Conn\n", "push"),
    "go": ("main.go", "package main\n\nimport \"example.com/zz\"\n\nfunc main() {\n"
                      "\tc := zz.Dial()\n\tc.Push(\"x\")\n}\n",
           "signatures:\n  zz.Dial: zz.Conn\n", "Push"),
    "java": ("Main.java", "import zz.Lib;\n\npublic class Main {\n"
                          "  public static void main(String[] a) {\n"
                          "    var c = Lib.dial();\n    c.push(\"x\");\n  }\n}\n",
             "signatures:\n  zz.Lib.dial: zq.Conn\n", "push"),
    "kotlin": ("Main.kt", "import zz.Lib\n\nfun main() {\n    val c = Lib.dial()\n"
                          "    c.push(\"x\")\n}\n",
               "signatures:\n  zz.Lib.dial: zq.Conn\n", "push"),
    "rust": ("lib.rs", "use zz::Conn;\n\npub fn run() {\n    let c = zz::Conn::open(\"a\");\n"
                       "    let d = c.dial();\n    d.push(\"x\");\n}\n",
             "signatures:\n  zz::Conn::dial: zq::Sock\n", "push"),
    "swift": ("main.swift", "import Zz\n\nfunc run() {\n    let c = Zz.dial()\n"
                            "    c.push(\"x\")\n}\n",
              "signatures:\n  Zz.dial: ZqConn\n", "push"),
    "objc": ("main.m", "#import <Zz/Zz.h>\n\nvoid run(void) {\n    id c = [ZzLib dial];\n"
                       "    [c push:@\"x\"];\n}\n",
             "signatures:\n  ZzLib.dial: ZqConn\n", "push:"),
}


def _surveyed_edges(tmp_path: Path, file: str, source: str) -> list:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / file).write_text(source)
    out = tmp_path / "survey.json"
    main(["survey", str(repo), "--out", str(out)])
    return json.loads(out.read_text())["edges"]


@pytest.mark.parametrize("language", sorted(_BY_LANGUAGE))
def test_each_analyzers_typed_receiver_is_counted(
        language: str, home: Path, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    """The real analyzer, the real row, the real count: one site with the
    file, none without. This is what holds ``_names_type`` to the shape each
    analyzer gives a typed receiver's target."""
    file, source, rows, method = _BY_LANGUAGE[language]
    catalogs = {language: load_catalog(language)}
    assert catalogs[language].is_supported, "reach: the language has a catalogue"

    before = community_typed_receiver_scope(
        _surveyed_edges(tmp_path, file, source), catalogs)
    assert before[0] == 0 and before[1] >= 1, "reach: a method call is there, untyped"

    path = _write(home, _NAME, _COMMUNITY + f"language: {language}\n" + rows)
    sites, total, names, files = community_typed_receiver_scope(
        _surveyed_edges(tmp_path, file, source), catalogs)
    assert (sites, names, files) == (1, [method], [str(path)])
    # rust draws no edge for a call on an untyped receiver, so the typed call
    # is one more call site there; elsewhere the same site changes its target.
    assert total in (before[1], before[1] + 1)

    # The same rows as the user's own file type the receiver and are not counted.
    path.write_text(f"language: {language}\n" + rows)
    _forget()
    assert community_typed_receiver_scope(
        _surveyed_edges(tmp_path, file, source), catalogs)[0] == 0


# -- the verdict, through the command ------------------------------------------------------

_APP = "import copy\n\n\ndef main(handle):\n    out = copy.copy(handle)\n    out.write('x')\n"
_ROWS = "language: python\nsignatures:\n  copy.copy: io.StringIO\n"
_CLAIMS = (
    'claims:\n'
    '  - {id: nowrite, text: "writes nothing to the file system", '
    "constraint: {boundary: fs_write, must_not_exist: true}}\n"
    '  - {id: flow, text: "key material does not reach code execution", '
    "constraint: {taint_flow: {source_taint: key_material, "
    "prohibited_sink_zone: code_execution}}}\n")


@pytest.fixture
def verdicts(home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """Run verify-claims on a small repository; ``(exit code, id -> (verdict,
    caveats by kind), everything printed)``."""
    repo = tmp_path / "repo"
    repo.mkdir()
    claims = tmp_path / "claims.yaml"
    claims.write_text(_CLAIMS)

    def run(source: str = _APP, fmt: str = "json"):
        (repo / "app.py").write_text(source)
        capsys.readouterr()
        code = main(["verify-claims", str(repo), "--claims", str(claims),
                     *(["--format", "json"] if fmt == "json" else [])])
        captured = capsys.readouterr()
        if fmt != "json":
            return code, {}, captured.out + captured.err
        report = json.loads(captured.out)
        return code, {
            v["claim_id"]: (v["verdict"], {c["kind"]: c for c in v["caveats"]})
            for v in report["verdicts"]}, captured.out + captured.err

    return run


class TestTheVerdict:
    def test_without_the_file_the_receiver_is_untyped_and_the_verdict_says_so(
            self, verdicts) -> None:
        code, by_id, _ = verdicts()
        assert code == 3
        for claim in ("nowrite", "flow"):
            verdict, caveats = by_id[claim]
            assert verdict == "confirmed_with_caveats"
            assert CAVEAT_UNKNOWN_RECEIVER_SCOPE in caveats
            assert CAVEAT_COMMUNITY_TYPED_RECEIVER not in caveats

    def test_with_a_community_file_neither_arm_reads_cleaner(
            self, verdicts, home: Path) -> None:
        """THE FILED CASE: exit 3 stays exit 3, on the boundary arm and on the
        taint arm."""
        path = _write(home, _NAME, _COMMUNITY + _ROWS)
        code, by_id, _ = verdicts()
        assert code == 3
        for claim in ("nowrite", "flow"):
            verdict, caveats = by_id[claim]
            assert verdict == "confirmed_with_caveats"
            caveat = caveats[CAVEAT_COMMUNITY_TYPED_RECEIVER]
            assert (caveat["sites"], caveat["method_calls"]) == (1, 2)
            assert caveat["entries"] == ["write"] and caveat["files"] == [str(path)]

    def test_the_users_own_file_types_the_receiver_and_the_verdict_is_bare(
            self, verdicts, home: Path) -> None:
        """The control: the same rows, vouched for, do clean the verdict. So
        the test above is not passing because nothing can."""
        _write(home, "mine.yaml", _ROWS)
        code, by_id, _ = verdicts()
        assert code == 0
        assert {by_id[c][0] for c in ("nowrite", "flow")} == {"confirmed"}

    def test_the_row_still_types_the_receiver_and_can_add_a_finding(
            self, verdicts, home: Path) -> None:
        """The adding half stays: typed as a socket by a community row, the
        send is found."""
        _write(home, _NAME, _COMMUNITY
               + "language: python\nsignatures:\n  copy.copy: socket.socket\n")
        source = ("import copy\n\n\ndef main(handle):\n    out = copy.copy(handle)\n"
                  "    out.sendall(b'x')\n")
        claims = ('claims:\n  - {id: nosend, text: "sends nothing to the network", '
                  "constraint: {boundary: net_send, must_not_exist: true}}\n")
        (Path(home).parents[2] / "claims.yaml").write_text(claims)
        _code, by_id, _ = verdicts(source)
        assert by_id["nosend"][0] == "violated"

    def test_a_community_file_whose_type_no_call_uses_leaves_the_verdict_bare(
            self, verdicts, home: Path) -> None:
        """It can stay away: a caveat that is always there is discounted."""
        _write(home, _NAME, _COMMUNITY + _ROWS)
        code, by_id, _ = verdicts("import os\n\n\ndef main():\n    return os.getpid()\n")
        assert code == 0
        assert [by_id[c] for c in ("nowrite", "flow")] == [("confirmed", {})] * 2

    def test_the_text_view_prints_the_sentence_and_no_word_of_the_file(
            self, verdicts, home: Path) -> None:
        _write(home, _NAME, _COMMUNITY + _ROWS)
        code, _, printed = verdicts(fmt="text")
        assert code == 3
        assert "community_typed_receiver" in printed
        assert "1 of 2 method call site(s)" in printed and _NAME in printed
        assert "provenance: community" in printed  # how to vouch
        # The caveat names the method and the file, not the type the file gives.
        sentences = [line for line in printed.splitlines()
                     if "community_typed_receiver" in line]
        assert sentences and all("StringIO" not in line for line in sentences)


class TestTheSentence:
    def test_it_gives_the_count_the_methods_and_the_files(self) -> None:
        caveat = _community_typed_receiver_caveat(
            2, 9, ["flush", "write"], ["/home/u/.config/hypergumbo/library_signatures.d/a.yaml"])
        assert caveat["kind"] == CAVEAT_COMMUNITY_TYPED_RECEIVER
        assert caveat["entries"] == ["flush", "write"]
        assert caveat["files"] == ["/home/u/.config/hypergumbo/library_signatures.d/a.yaml"]
        assert "At 2 of 9 method call site(s)" in caveat["detail"]
        assert "(a.yaml)" in caveat["detail"] and "flush, write." in caveat["detail"]

    def test_long_lists_are_cut_with_a_count_of_the_rest(self) -> None:
        names = [f"m{i:02d}" for i in range(40)]
        files = [f"/x/f{i:02d}.yaml" for i in range(40)]
        caveat = _community_typed_receiver_caveat(40, 40, names, files)
        assert caveat["entries"] == names and caveat["files"] == files
        assert caveat["detail"].count("more)") == 2
        assert "m39" not in caveat["detail"] and "f39.yaml" not in caveat["detail"]
