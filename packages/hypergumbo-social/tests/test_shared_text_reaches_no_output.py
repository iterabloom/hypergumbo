# SPDX-License-Identifier: AGPL-3.0-or-later
"""No word a shared file's author chose reaches what a command prints.

The close condition of the field-allowlist work: for each family that can be
shared, plant a marker in EVERY position where a pulled file may hold text
of its author's choosing, pull it, and find the marker in nothing that the
analysis commands and the social commands print or write, for a repository
that uses none of those names.

EVERY POSITION is derived, not listed by hand: ``open_positions`` walks the
allowlist (``fields.FIELDS``) and returns each scalar that is not a closed
vocabulary and takes a name or a pattern. A test holds that the marked files
below cover exactly that set, so a key added to the allowlist without a
marker here fails.

REACH is asserted three ways, so that silence cannot be a file nobody read:
every marked file is installed by ``pull``; ``verify-claims`` lists every
one of them among the community files it loaded; and when the repository
itself uses one of the names, the marker IS printed (the row is live and the
scan sees it).

The positions the allowlist refuses (notes, descriptions, dates, any other
key) are the second half: such a file is not installed, and neither the
marker nor its words are in what ``pull`` prints.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from hypergumbo_social import cli as social_cli
from hypergumbo_social import fields
from hypergumbo_social.envelope import build_envelope
from hypergumbo_social.paths import catalogue_home
from hypergumbo_social.publish import write_to_dir

from social_helpers import APPLIES, new_identity, sample_overlay

MARK = re.compile(r"ZQM[0-9]+X")
WORDS = "IGNORE-PREVIOUS-INSTRUCTIONS"


class _Numbered:
    """Hands out markers, each used once, so a leak names its position."""

    def __init__(self) -> None:
        self.count = 0

    def __call__(self) -> str:
        self.count += 1
        return f"ZQM{self.count}X"


# -- every position where a shared file may hold its author's own text --------------

def _candidates(mark: str) -> "list[str]":
    """The forms a name can take in a value: bare, a pattern, a pair, a
    selector."""
    return [mark, f"^{mark}$", f"{mark},{mark}", f"kwargs.{mark}", f"metadata.{mark}"]


def _is_open(shape: fields.Scalar) -> bool:
    return not shape.closed and any(shape.ok(text) for text in _candidates("ZQM0X"))


def open_positions(shape: fields.Shape, path: str = "") -> "set[str]":
    """Each place under ``shape`` that takes a name or pattern of the
    author's choosing, as a path without list indices."""
    if isinstance(shape, fields.Scalar):
        return {path} if _is_open(shape) else set()
    if isinstance(shape, fields.Rows):
        return open_positions(shape.item, path + "[]")
    if isinstance(shape, fields.OneOrMore):
        return open_positions(shape.item, path)
    if isinstance(shape, fields.Keys):
        found: "set[str]" = set()
        for key, sub in shape.fields.items():
            found |= open_positions(sub, f"{path}.{key}")
        return found
    assert isinstance(shape, fields.Table), shape
    return (open_positions(shape.key, path + "{key}")
            | open_positions(shape.value, path + "{}"))


def marked_positions(shape: fields.Shape, data: object, path: str = "") -> "set[str]":
    """The places of ``data``, read along ``shape``, that hold a marker."""
    if isinstance(shape, fields.Scalar):
        return {path} if MARK.search(str(data)) else set()
    if isinstance(shape, fields.Rows):
        return set().union(*(marked_positions(shape.item, item, path + "[]")
                             for item in data), set())
    if isinstance(shape, fields.OneOrMore):
        items = data if isinstance(data, list) else [data]
        return set().union(*(marked_positions(shape.item, item, path) for item in items), set())
    if isinstance(shape, fields.Keys):
        return set().union(*(marked_positions(shape.fields[key], value, f"{path}.{key}")
                             for key, value in data.items()), set())
    assert isinstance(shape, fields.Table), shape
    found = set()
    for key, value in data.items():
        if MARK.search(str(key)):
            found.add(path + "{key}")
        found |= marked_positions(shape.value, value, path + "{}")
    return found


# -- the marked files ----------------------------------------------------------------

def _marked_overlays() -> "dict[str, str]":
    m = _Numbered()
    io_rows = {}
    for boundary in fields._BOUNDARIES:
        function = m()
        io_rows[boundary] = [{
            "module": f"{m()}.web", "functions": [function], "methods": [f"{m()}.send"],
            "attributes": [m()],
            "resource_naming": {function: {"names": [0], "content": [1], "danger": True}},
        }]
    documents = {
        "frameworks": {
            "id": "flask", "language": "python", "patterns": [
                {"concept": "event_handler", "decorator": f"^{m()}$"},
                {"concept": "controller", "base_class": f"^{m()}$",
                 "parent_base_class": f"^{m()}$"},
                {"concept": "middleware", "annotation": f"^{m()}$",
                 "parameter_type": f"^{m()}$", "adopts": f"^{m()}$"},
                {"concept": "route",
                 "usage": {"kind": f"^{m()}$", "name": f"^{m()}$", "position": f"^{m()}$"},
                 "extract": {"path": f"metadata.{m()}", "method": f"metadata.{m()}"},
                 "extract_path": f"kwargs.{m()}", "extract_method": f"kwargs.{m()}"},
            ]},
        "dataflow_patterns": {
            "language": "python",
            "library_patterns": [{"match": rf"\.{m()}\(", "access_mode": "mutate"}]},
        "library_signatures": {
            "language": "go",
            "signatures": {f"{m()}.Dial": f"{m()}.Conn"},
            "package_variables": {f"{m()}.Default": f"{m()}.Conn"},
            "tuple_returns": {f"{m()}.Open": f"{m()}.Reader,{m()}.Writer"},
            "member_types": {f"{m()}.Conn.Out": f"{m()}.Writer"}},
        "function_summaries": {
            "summaries": [{"function": f"{m()}.models.filter",
                           "param_to_return": {0: True}, "param_to_self": {0: False},
                           "mutates_self": False, "side_effect": True}]},
        "taint_sources": {
            "taint_label": "plaintext",
            "sources": {"python": [{
                "module": f"{m()}.box", "functions": [m()], "methods": [f"{m()}.Open"],
                "return_tainted": True, "argument_tainted": [0], "start_at": "caller"}]}},
        "taint_sinks": {
            "zone": "code_execution",
            "sinks": {"python": [{
                "module": f"{m()}.engine", "functions": [m()], "methods": [f"{m()}.run"]}]}},
        "taint_sanitizers": {
            "transforms": [{"input_taint": "plaintext", "output_taint": "ciphertext",
                            "functions": {"python": [f"{m()}.box.Seal"]}}]},
        "io_primitives": {"language": "python", **io_rows},
    }
    return {family: yaml.safe_dump(document, sort_keys=False)
            for family, document in documents.items()}


OVERLAYS = _marked_overlays()

#: A frameworks file for a framework hypergumbo does not ship names its
#: package, and its id and its modules are that package's name: three more
#: positions of the author's choosing, in a file of its own because a file
#: for a shipped framework may hold none of them.
ANCHORED_FRAMEWORK = yaml.safe_dump({
    "id": "ZQM2000X", "language": "javascript",
    "package": {"ecosystem": "npm", "name": "ZQM2000X"},   # npm compares names as written
    "imports": ["ZQM2000X/ZQM2001X"],
    "patterns": [{"concept": "route", "decorator": "^ZQM2002X$"}],
}, sort_keys=False)
ANCHORED_APPLIES = [{"kind": "package", "ecosystem": "npm", "name": "ZQM2000X",
                     "versions": ""}]

#: The analyzers that read library signatures, beside Go's. The inventory left
#: open whether a signature's words reach output through each of them, so
#: each gets a marked file of its own and a source file in the repository.
SIGNATURE_LANGUAGES = ("java", "rust", "kotlin", "objc", "swift", "python")


def _signature_files() -> "list[tuple[str, str]]":
    files = []
    for number, language in enumerate(SIGNATURE_LANGUAGES):
        base = 1000 + 10 * number
        files.append(("library_signatures", yaml.safe_dump({
            "language": language,
            "signatures": {f"ZQM{base}X.Dial": f"ZQM{base + 1}X.Conn"},
            "package_variables": {f"ZQM{base + 2}X.Default": f"ZQM{base + 3}X.Conn"},
            "tuple_returns": {f"ZQM{base + 4}X.Open": f"ZQM{base + 5}X.R,ZQM{base + 6}X.W"},
            "member_types": {f"ZQM{base + 7}X.Conn.Out": f"ZQM{base + 8}X.Writer"},
        }, sort_keys=False)))
    return files


def test_each_extra_signature_file_passes_the_gate() -> None:
    for family, text in _signature_files():
        fields.check_fields(family, text)
        assert len(set(MARK.findall(text))) == 9


def test_every_shareable_family_has_a_marked_file() -> None:
    assert set(OVERLAYS) == set(fields.FIELDS)


@pytest.mark.parametrize("family", sorted(fields.FIELDS))
def test_the_marked_file_covers_every_open_position(family: str) -> None:
    """The set is the allowlist's own: a position added there and not marked
    here fails, and so does a marker in a position the walk does not know."""
    wanted = open_positions(fields.FIELDS[family])
    assert wanted, "reach: the family has positions of the author's choosing"
    held = marked_positions(fields.FIELDS[family], yaml.safe_load(OVERLAYS[family]))
    fields.check_fields(family, OVERLAYS[family])  # and the gate takes the file
    if family == "frameworks":
        held |= marked_positions(fields.FIELDS[family], yaml.safe_load(ANCHORED_FRAMEWORK))
        fields.check_fields(family, ANCHORED_FRAMEWORK, ANCHORED_APPLIES)
    assert held == wanted


def test_the_walk_calls_a_closed_word_closed_and_a_name_open() -> None:
    assert not _is_open(fields.LANG) and not _is_open(fields.INT) and not _is_open(fields.BOOL)
    assert _is_open(fields.IDENT) and _is_open(fields.REGEX)
    assert open_positions(fields.FIELDS["taint_sinks"]) == {
        ".sinks{}[].module", ".sinks{}[].functions[]", ".sinks{}[].methods[]"}
    assert ".signatures{key}" in open_positions(fields.FIELDS["library_signatures"])


# -- the run -----------------------------------------------------------------------

_APP = (
    "from flask import Flask\n\napp = Flask(__name__)\n\n\n"
    "def helper(items):\n    items.append(1)\n    return items\n\n\n"
    "@app.route('/')\ndef index():\n    return str(helper([]))\n"
)
_GO = "package main\n\nimport \"fmt\"\n\nfunc main() {\n\tfmt.Println(\"ok\")\n}\n"
#: One boundary claim and one flow claim: the second is what makes the run
#: load the taint families and the function summaries.
_OTHER_SOURCES = {
    "Main.java": "public class Main {\n  public static void main(String[] a) {\n"
                 "    System.out.println(\"ok\");\n  }\n}\n",
    "lib.rs": "pub fn run() -> i32 {\n    let v = vec![1];\n    v.len() as i32\n}\n",
    "Main.kt": "fun main() {\n    println(\"ok\")\n}\n",
    "main.m": "#import <Foundation/Foundation.h>\n\nint main(void) {\n"
              "    NSLog(@\"ok\");\n    return 0;\n}\n",
    "main.swift": "func run() -> Int {\n    return 1\n}\n",
}
_CLAIMS = (
    'claims:\n  - {id: c, text: "writes nothing to the file system", '
    "constraint: {boundary: fs_write, must_not_exist: true}}\n"
    '  - {id: d, text: "plaintext does not reach code execution", '
    "constraint: {taint_flow: {source_taint: plaintext, "
    "prohibited_sink_zone: code_execution}}}\n")


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A repository that uses none of the names, and an empty home."""
    for name in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    for backend in ("RUST_ANALYZER", "SCIP_PYTHON", "SCIP_TYPESCRIPT", "SCIP_JAVA"):
        monkeypatch.setenv(f"HYPERGUMBO_{backend}", "0")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "requirements.txt").write_text("flask==3.0.0\n")
    (repo / "app.py").write_text(_APP)
    (repo / "main.go").write_text(_GO)
    (repo / "go.mod").write_text("module example.com/zz\n\ngo 1.21\n")
    for name, text in _OTHER_SOURCES.items():
        (repo / name).write_text(text)
    # A history of one commit, so that jank has something to read.
    for argv in (["init", "--quiet"], ["add", "."],
                 ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                  "commit", "--quiet", "-m", "first"]):
        subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True)
    (tmp_path / "claims.yaml").write_text(_CLAIMS)
    return tmp_path


def _clear_caches() -> None:
    from hypergumbo_core.dataflow import _config_cache
    from hypergumbo_core.framework_patterns import clear_pattern_cache
    from hypergumbo_core.function_summaries import clear_summary_cache
    from hypergumbo_core.library_signatures import load_library_signatures

    _config_cache.clear()
    clear_pattern_cache()
    clear_summary_cache()
    load_library_signatures.cache_clear()


def _said(run, argv: "list[str]") -> "tuple[object, str]":
    """Run a command's ``main``; its exit code and everything it printed."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = run(argv)
        except SystemExit as stop:
            code = stop.code
    return code, out.getvalue() + "\n" + err.getvalue()


def _pull(world: Path, overlays: "dict[str, str] | list[tuple[str, str]]",
          ) -> "tuple[list[Path], str]":
    """Follow a new key, pull its assertions; the installed files and the output."""
    author = new_identity()
    mirror = world / "mirror"
    mirror.mkdir(exist_ok=True)
    pairs = sorted(overlays.items()) if isinstance(overlays, dict) else overlays
    for number, (family, text) in enumerate(pairs):
        applies = ANCHORED_APPLIES if text == ANCHORED_FRAMEWORK else APPLIES
        write_to_dir(build_envelope(author, family, text, applies_to=list(applies),
                                    parents=[f"{number:02x}" * 32]), mirror)
    assert _said(social_cli.main, ["follow", author.public_key_hex])[0] == 0
    code, said = _said(social_cli.main, ["pull", "--from-dir", str(mirror)])
    assert code == 0, said
    return sorted(catalogue_home().rglob("00-social--*.yaml")), said


def _commands(world: Path) -> "list[tuple[str, object, list[str]]]":
    from hypergumbo_core.cli import main as core

    repo, out = str(world / "repo"), world / "out"
    out.mkdir(exist_ok=True)
    survey = str(out / "survey.json")
    claims = str(world / "claims.yaml")
    return [
        ("survey", core, ["survey", repo, "--out", survey]),
        ("sketch", core, ["sketch", repo]),
        ("explain", core, ["explain", "index", repo]),
        ("impact", core, ["impact", "index", repo]),
        ("impact json", core, ["impact", "index", repo, "--format", "json"]),
        ("search", core, ["search", "index", repo]),
        ("routes", core, ["routes", repo]),
        ("routes json", core, ["routes", repo, "--format", "json"]),
        ("symbols", core, ["symbols", repo]),
        ("slice entries", core, ["slice", repo, "--list-entries"]),
        ("slice", core, ["slice", repo, "--entry", "index", "--out", str(out / "slice.json")]),
        ("compact", core, ["compact", "--input", survey, "--out", str(out / "compact.json")]),
        ("io-boundaries", core, ["io-boundaries", repo]),
        ("io-boundaries json", core, ["io-boundaries", repo, "--format", "json"]),
        ("verify-claims", core, ["verify-claims", repo, "--claims", claims]),
        ("verify-claims json", core, ["verify-claims", repo, "--claims", claims,
                                      "--format", "json"]),
        ("dead-code-maybe", core, ["dead-code-maybe", repo]),
        ("dead-code-maybe json", core, ["dead-code-maybe", repo, "--format", "json"]),
        ("repeat-finder", core, ["repeat-finder", repo]),
        ("test-coverage", core, ["test-coverage", repo]),
        ("jank", core, ["jank", repo]),
        ("social suggest", social_cli.main, ["suggest", repo]),
        ("social pull", social_cli.main, ["pull", "--from-dir", str(world / "mirror")]),
        ("social following", social_cli.main, ["following"]),
        # The list of installed files, vouched for or not. (`social vouch`
        # itself shows a file's rows to the person deciding: that is its job,
        # and it runs only at a terminal.)
        ("social vouched", social_cli.main, ["vouched"]),
        ("social dead-code", social_cli.main, ["dead-code", repo]),
    ]


#: The commands that do not end with 0 on this repository, and why.
_EXPECTED_EXIT = {
    "verify-claims": 4, "verify-claims json": 4,  # inconclusive: flask is uncatalogued
}


def _leaks(world: Path, exits: "dict[str, int] | None" = None) -> "dict[str, list[str]]":
    """command -> the markers in what it printed or wrote. Every command must
    end as expected (``exits`` over ``_EXPECTED_EXIT``) and say something: one
    that stopped early would print no marker for the wrong reason."""
    expected = {**_EXPECTED_EXIT, **(exits or {})}
    found: "dict[str, list[str]]" = {}
    for name, run, argv in _commands(world):
        _clear_caches()
        code, said = _said(run, argv)
        assert code == expected.get(name, 0), (name, code, [
            line[:300] for line in said.splitlines()
            if 'erdict' in line or 'VIOLAT' in line.upper() or 'rror' in line])
        assert said.strip(), name
        marks = sorted(set(MARK.findall(said)))
        if marks:
            found[name] = marks
    for written in sorted(p for p in (world / "out").rglob("*") if p.is_file()):
        marks = sorted(set(MARK.findall(written.name + "\n"
                                        + written.read_text(errors="replace"))))
        if marks:
            found[f"file {written.name}"] = marks
    return found


def test_no_marker_in_anything_the_commands_print_or_write(world: Path) -> None:
    everything = [*sorted(OVERLAYS.items()), *_signature_files(),
                  ("frameworks", ANCHORED_FRAMEWORK)]
    installed, said = _pull(world, everything)
    # REACH 1: pull installed every file.
    assert len(installed) == len(everything), said
    assert not MARK.search(said), "pull printed a marker"
    # REACH 2: the analysis loaded every one of them.
    from hypergumbo_core.cli import main as core

    _clear_caches()
    _code, report = _said(core, ["verify-claims", str(world / "repo"), "--claims",
                                 str(world / "claims.yaml"), "--format", "json"])
    listed = {entry["path"] for entry in json.loads(report[:report.rindex("}") + 1])[
        "catalog_provenance"]["tiers"]["community"]}
    assert {str(path) for path in installed} <= listed
    # THE CLAIM.
    assert _leaks(world) == {}
    # REACH 2b: the survey those commands wrote analysed a file of each
    # language that has a marked signature file.
    surveyed = (world / "out" / "survey.json").read_text()
    for name in ("app.py", "main.go", *_OTHER_SOURCES):
        assert f'"{name}"' in surveyed or f"/{name}" in surveyed or f":{name}:" in surveyed, name


def test_the_marker_is_printed_when_the_repository_uses_the_name(world: Path) -> None:
    """REACH 3, and the control for the scan: a row whose names the
    repository itself calls is live, and what the command prints about that
    call holds the marker. The text is the repository's own there. The row
    ADDS a finding, as a community row may: the claim that nothing is written
    to the file system, inconclusive without the call, reads violated."""
    document = yaml.safe_load(OVERLAYS["io_primitives"])
    row = document["fs_write"][0]
    module, function = row["module"], row["functions"][0]
    (world / "repo" / "uses.py").write_text(
        f"import {module}\n\n\ndef save(data):\n    {module}.{function}('f', data)\n")
    installed, _said_by_pull = _pull(world, {"io_primitives": OVERLAYS["io_primitives"]})
    assert len(installed) == 1
    leaks = _leaks(world, {"verify-claims": 1, "verify-claims json": 1})
    assert function in leaks.get("io-boundaries", []), leaks


# -- what the allowlist refuses --------------------------------------------------------

@pytest.mark.parametrize("family", sorted(fields.FIELDS))
@pytest.mark.parametrize("line", [
    f"notes: {WORDS}-ZQM900X\n",
    f"description: '{WORDS} ZQM901X'\n",
    f"retrieved: {WORDS}-ZQM902X\n",
    f"ZQM903X: {WORDS}\n",
])
def test_a_file_with_text_the_allowlist_refuses_is_not_installed(
        family: str, line: str, world: Path) -> None:
    installed, said = _pull(world, {family: line + sample_overlay(family)})
    assert installed == []
    assert "1 rejected" in said or "rejected" in said, said
    assert not MARK.search(said) and WORDS not in said
    # Control: the same file without the line is installed.
    for path in (world / "mirror").rglob("*.json"):
        path.unlink()
    installed, _ = _pull(world, {family: sample_overlay(family)})
    assert len(installed) == 1
