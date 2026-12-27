# SPDX-License-Identifier: AGPL-3.0-or-later
"""A community definition for a framework hypergumbo does not ship is
switched on by package use, and labels only the package's names.

ADR-0069, "A pulled frameworks file is switched on by package use". A
community file in the user's ``frameworks.d`` for an id no shipped file has
is a definition of its own. When it is anchored to a package (it states
``package:``, its id is that package's name, and its ``imports:`` are that
package's own modules):

- SWITCHED ON, in auto mode, for a repository that both declares the
  package in a manifest and imports it from a production file;
- NAMES ONLY: a row labels a symbol only where the matched name is written
  qualified by one of the modules or is imported from one by the file
  itself. Importing the package somewhere in the file is not enough, so a
  row as wide as ``^.*$`` still labels nothing but the package's names.

A file that is not anchored stays as it was: off unless the user names its
id with ``--frameworks``. So does everything about shipped frameworks.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core import framework_patterns as fp
from hypergumbo_core.cli import main
from hypergumbo_core.framework_evidence import ImportEvidence
from hypergumbo_core.framework_patterns import (
    FrameworkPatternDef,
    anchored_to_package,
    clear_pattern_cache,
    community_package_definitions,
    load_framework_patterns,
    package_key,
    within_package,
)
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.yaml_catalogs import CatalogueError

_COMMUNITY = "provenance: community\n"
_ROWS = (
    "patterns:\n"
    "  - concept: route\n    decorator: '^(route|zzfw\\.task|handler|app\\.get)$'\n"
    "  - concept: controller\n    base_class: '^(V|zzfw\\.View)$'\n")
_ANCHORED = ("id: zzfw\nlanguage: python\npackage: {ecosystem: pypi, name: zzfw}\n"
             "imports: [zzfw]\n" + _ROWS)


@pytest.fixture
def channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    for backend in ("RUST_ANALYZER", "SCIP_PYTHON", "SCIP_TYPESCRIPT", "SCIP_GO", "SCIP_JAVA"):
        monkeypatch.setenv(f"HYPERGUMBO_{backend}", "0")
    directory = tmp_path / "config" / "hypergumbo" / "frameworks.d"
    directory.mkdir(parents=True)
    clear_pattern_cache()
    yield directory
    clear_pattern_cache()


def _write(channel: Path, name: str, text: str) -> Path:
    path = channel / name
    path.write_text(text)
    clear_pattern_cache()
    return path


# -- the anchoring check ------------------------------------------------------------

@pytest.mark.parametrize("ecosystem, a, b, same", [
    ("pypi", "Zz_Fw", "zz.fw", True), ("pypi", "zzfw", "zzfwx", False),
    ("cargo", "zz_fw", "ZZ-fw", True), ("rubygems", "ZzFw", "zzfw", True),
    ("packagist", "Zz/Fw", "zz/fw", True),
    ("npm", "zzfw", "ZZFW", False), ("go", "example.com/zz", "example.com/ZZ", False),
])
def test_a_package_name_is_compared_as_its_ecosystem_compares(ecosystem, a, b, same):
    assert (package_key(ecosystem, a) == package_key(ecosystem, b)) is same


@pytest.mark.parametrize("ecosystem, name, module, inside", [
    ("pypi", "zzfw", "zzfw", True), ("pypi", "zzfw", "zzfw.web", True),
    ("pypi", "zz-fw", "ZZ_fw.web", True), ("pypi", "zz.fw", "zz_fw", True),
    ("pypi", "zzfw", "zzfwx", False), ("pypi", "zzfw", "os", False),
    ("pypi", "zzfw", "zzfw/web", False),
    ("npm", "@zz/fw", "@zz/fw", True), ("npm", "@zz/fw", "@zz/fw/web", True),
    ("npm", "@zz/fw", "@zz/fwx", False), ("npm", "zzfw", "ZZFW", False),
    ("cargo", "zz-fw", "zz_fw::web", True), ("cargo", "zz-fw", "zz_fw.web", False),
    ("go", "example.com/zz", "example.com/zz/web", True),
    ("go", "example.com/zz", "example.com/zzz", False),
    ("rubygems", "ZzFw", "zzfw/web", True),
    ("maven", "zzfw", "zzfw", False), ("packagist", "zz/fw", "zz/fw", False),
])
def test_a_module_is_the_packages_own_or_under_it(ecosystem, name, module, inside):
    assert within_package(ecosystem, name, module) is inside


@pytest.mark.parametrize("framework_id, package, modules, anchored", [
    ("zzfw", ("pypi", "zzfw"), ["zzfw"], True),
    ("zz-fw", ("pypi", "zz-fw"), ["zz_fw", "zz_fw.web"], True),
    # One spelling: the one the ecosystem compares names by.
    ("zz-fw", ("pypi", "ZZ_fw"), ["zz_fw"], False),          # the stated name is not it
    ("ZZ_fw", ("pypi", "zz-fw"), ["zz_fw"], False),          # the id is not it
    ("Zzfw", ("pypi", "Zzfw"), ["zzfw"], False),
    ("ZzFw", ("npm", "ZzFw"), ["ZzFw/web"], True),           # npm compares as written
    ("zzfw", None, ["zzfw"], False),
    ("zzfw", ("pypi", "zzfw"), [], False),
    ("other", ("pypi", "zzfw"), ["zzfw"], False),
    ("zzfw", ("pypi", "zzfw"), ["zzfw", "os"], False),
    ("zzfw", ("maven", "zzfw"), ["zzfw"], False),
])
def test_the_anchoring_check(framework_id, package, modules, anchored):
    assert anchored_to_package(framework_id, package, modules) is anchored


# -- the package key of a file ------------------------------------------------------------

def test_a_files_package_is_read_and_a_malformed_one_refused():
    read = FrameworkPatternDef.from_dict(
        {"id": "zzfw", "language": "python", "package": {"ecosystem": "pypi", "name": "zzfw"}})
    assert read.package == ("pypi", "zzfw") and read.names_only is False
    assert FrameworkPatternDef.from_dict({"id": "x", "language": "python"}).package is None
    for bad in ("zzfw", {"name": "zzfw"}, {"ecosystem": "pypi", "name": ""},
                {"ecosystem": "pypi", "name": "zzfw", "more": "x"},
                {"ecosystem": "pypi", "name": 3}):
        with pytest.raises(ValueError, match="package must give exactly"):
            FrameworkPatternDef.from_dict({"id": "x", "language": "python", "package": bad})


def test_a_community_file_with_a_malformed_package_is_refused_without_its_text(channel):
    _write(channel, "a.yaml", _COMMUNITY + "id: zzfw\nlanguage: python\npackage: ZQM1X\n")
    with pytest.raises(CatalogueError) as refused:
        load_framework_patterns("zzfw")
    assert "a.yaml" in str(refused.value) and "ZQM1X" not in str(refused.value)


# -- which definitions are by package use ---------------------------------------------------

def test_an_anchored_community_file_alone_is_names_only(channel):
    _write(channel, "00-social--aaaaaaaa--bbbbbbbb.yaml", _COMMUNITY + _ANCHORED)
    definition = load_framework_patterns("zzfw")
    assert definition.names_only and definition.imports == ["zzfw"]
    assert [d.id for d in community_package_definitions()] == ["zzfw"]


def test_its_evidence_is_an_import_whatever_the_file_says(channel):
    _write(channel, "a.yaml", _COMMUNITY + "evidence: dependency\n" + _ANCHORED)
    assert load_framework_patterns("zzfw").evidence == "import"


def test_several_files_for_one_package_unite_their_modules_and_rows(channel):
    _write(channel, "a.yaml", _COMMUNITY + _ANCHORED)
    _write(channel, "b.yaml", _COMMUNITY + _ANCHORED.replace("[zzfw]", "[zzfw.cli, zzfw]"))
    definition = load_framework_patterns("zzfw")
    assert definition.names_only and definition.imports == ["zzfw", "zzfw.cli"]
    assert len(definition.patterns) == 4


@pytest.mark.parametrize("text", [
    "id: zzfw\nlanguage: python\n" + _ROWS,                                  # no package
    "id: zzfw\nlanguage: python\npackage: {ecosystem: pypi, name: zzfw}\n" + _ROWS,
    _ANCHORED.replace("id: zzfw", "id: other"),                              # id is not it
    _ANCHORED.replace("[zzfw]", "[zzfw, os]"),                               # a foreign module
    _ANCHORED.replace("pypi", "maven"),                                      # names no module
])
def test_a_file_that_is_not_anchored_is_not_by_package_use(channel, text):
    """It stays what it was: a definition that runs when the user names it."""
    _write(channel, "a.yaml", _COMMUNITY + text)
    framework_id = "other" if "id: other" in text else "zzfw"
    definition = load_framework_patterns(framework_id)
    assert definition is not None and not definition.names_only
    assert community_package_definitions() == []


def test_files_that_disagree_on_the_package_are_not_by_package_use(channel):
    _write(channel, "a.yaml", _COMMUNITY + _ANCHORED)
    _write(channel, "b.yaml", _COMMUNITY + _ANCHORED.replace("pypi", "npm"))
    assert not load_framework_patterns("zzfw").names_only


def test_a_shipped_framework_an_alias_and_the_users_own_file_are_left_alone(channel):
    # A community file for a shipped id adds rows to the shipped definition.
    _write(channel, "a.yaml", _COMMUNITY + _ANCHORED.replace("zzfw", "flask"))
    assert not load_framework_patterns("flask").names_only
    # An alias of a shipped file, and a convention id, are not candidates.
    alias = sorted(fp._FRAMEWORK_ALIASES)[0]
    convention = sorted(fp._CONVENTION_PATTERN_IDS)[0]
    for number, taken in enumerate((alias, convention)):
        _write(channel, f"taken{number}.yaml", _COMMUNITY + (
            f"id: {taken}\nlanguage: python\npackage: {{ecosystem: pypi, name: {taken}}}\n"
            f"imports: [{taken.replace('-', '_')}]\n" + _ROWS))
    assert community_package_definitions() == []
    # The user's own file for an id replaces the community one: theirs to name.
    _write(channel, "b.yaml", _COMMUNITY + _ANCHORED)
    assert [d.id for d in community_package_definitions()] == ["zzfw"]
    _write(channel, "zzfw.yaml", _ANCHORED)
    assert not load_framework_patterns("zzfw").names_only
    assert community_package_definitions() == []


def test_a_community_file_with_no_id_is_no_candidate(channel):
    _write(channel, "a.yaml", _COMMUNITY + "language: python\n" + _ROWS)
    assert community_package_definitions() == []


# -- what a file itself imports ---------------------------------------------------------------

def _symbol(path: str, name: str = "f") -> Symbol:
    return Symbol(id=f"python:{path}:1-2:{name}:function", name=name, kind="function",
                  language="python", path=path, span=Span(1, 2, 0, 0))


def _import(src: Symbol, module: str, name: str) -> Edge:
    return Edge.create(src=src.id, dst=f"python:{module}:0-0:{name}:external_symbol",
                       edge_type="imports", line=1, origin="python",
                       origin_run_id="uuid:test")


def test_binds_reads_the_names_a_file_imports_from_a_module_or_under_it():
    a, b = _symbol("a.py"), _symbol("b.py")
    evidence = ImportEvidence([a, b], [
        _import(a, "zzfw", "route"), _import(a, "zzfw.web", "handler"),
        _import(a, "zzfw", "zzfw"), _import(a, "other", "mark"),
        _import(b, "other", "route")])
    modules = frozenset({"zzfw"})
    assert evidence.binds("a.py", "route", modules)
    assert evidence.binds("a.py", "handler", modules)      # from a module under it
    assert evidence.binds("a.py", "zzfw", modules)         # ``import zzfw``
    assert not evidence.binds("a.py", "mark", modules)     # another package's name
    assert not evidence.binds("a.py", "missing", modules)
    assert not evidence.binds("b.py", "route", modules)    # the same name, from elsewhere
    assert not evidence.binds("c.py", "route", modules)    # a file with no imports
    assert not evidence.binds("a.py", "route", frozenset({"zzfwx"}))


# -- through the analysis ------------------------------------------------------------------------

_APP = (
    "import zzfw\nfrom zzfw import route, View as V\nfrom zzfw.web import handler\n"
    "from other import mark\n\n\n"
    "@route('/a')\ndef a():\n    return 1\n\n\n"
    "@zzfw.task\ndef b():\n    return 2\n\n\n"
    "@handler\ndef c():\n    return 3\n\n\n"
    "class D(V):\n    pass\n\n\n"
    "class E(zzfw.View):\n    pass\n\n\n"
    "app = zzfw.App()\n\n\n@app.get('/e')\ndef e():\n    return 5\n\n\n"
    "@mark\ndef f():\n    return 6\n")
_ELSEWHERE = "import other\n\n\n@other.mark\ndef g():\n    return 7\n\n\n@route\ndef h():\n    return 8\n"


@pytest.fixture
def surveyed(channel: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    """Survey a small repository; ``(frameworks, name -> its concepts)``."""
    made = iter(range(100))

    def go(requirements: str = "zzfw==1.0\n", app: str = _APP, *argv: str,
           manifest: str = "requirements.txt", test_only: bool = False):
        repo = tmp_path / f"repo{next(made)}"
        (repo / "tests").mkdir(parents=True)
        (repo / ("tests/test_app.py" if test_only else "app.py")).write_text(app)
        (repo / "elsewhere.py").write_text(_ELSEWHERE)
        (repo / manifest).write_text(requirements)
        out = repo.parent / f"{repo.name}.json"
        clear_pattern_cache()
        main(["survey", str(repo), "--out", str(out), *argv])
        capsys.readouterr()
        survey = json.loads(out.read_text())
        return survey["profile"]["frameworks"], {
            node["name"]: sorted({c["concept"] for c in
                                  (node.get("meta") or {}).get("concepts", [])
                                  if c.get("framework") == "zzfw"})
            for node in survey["nodes"] if node.get("kind") in ("function", "class")}
    return go


_LABELLED = {"a": ["route"], "b": ["route"], "c": ["route"], "E": ["controller"]}


def _only(labelled: dict) -> dict:
    return {name: labelled.get(name, []) for name in "a b c D E e f g h".split()}


def test_a_project_that_declares_and_imports_the_package_switches_it_on(channel, surveyed):
    _write(channel, "00-social--aaaaaaaa--bbbbbbbb.yaml", _COMMUNITY + _ANCHORED)
    frameworks, concepts = surveyed()
    assert frameworks == ["zzfw"]
    # a: imported name. b, E: written qualified. c: imported from a module
    # under the package. Not D (renamed on import), not e (a value's
    # attribute), not f and g (another package), not h (``route`` in a file
    # that does not import it).
    assert concepts == _only(_LABELLED)


def test_wide_rows_still_label_only_the_packages_names(channel, surveyed):
    wide = _ANCHORED.replace("'^(route|zzfw\\.task|handler|app\\.get)$'", "'^.*$'").replace(
        "'^(V|zzfw\\.View)$'", "'^.*$'")
    _write(channel, "a.yaml", _COMMUNITY + wide)
    assert surveyed()[1] == _only(_LABELLED)


@pytest.mark.parametrize("requirements, manifest", [
    ("requests==2.0\n", "requirements.txt"),                       # imported, not declared
    ('{"dependencies": {"zzfw": "1.0"}}\n', "package.json"),       # another ecosystem's
])
def test_a_package_the_project_does_not_declare_stays_off(
        channel, surveyed, requirements, manifest):
    _write(channel, "a.yaml", _COMMUNITY + _ANCHORED)
    frameworks, concepts = surveyed(requirements, manifest=manifest)
    assert frameworks == [] and concepts == _only({})


def test_a_package_declared_and_never_imported_stays_off(channel, surveyed):
    _write(channel, "a.yaml", _COMMUNITY + _ANCHORED)
    frameworks, concepts = surveyed(app="import other\n\n\ndef a():\n    return 1\n")
    assert frameworks == []


def test_a_package_only_tests_import_stays_off(channel, surveyed):
    _write(channel, "a.yaml", _COMMUNITY + _ANCHORED)
    assert surveyed(test_only=True)[0] == []


def test_the_name_is_matched_as_the_ecosystem_spells_it(channel, surveyed):
    _write(channel, "a.yaml", _COMMUNITY + _ANCHORED)
    assert surveyed("ZZFW>=1\n")[0] == ["zzfw"]


def test_without_the_file_nothing_is_switched_on(channel, surveyed):
    assert surveyed() == ([], _only({}))


def test_a_file_that_is_not_anchored_runs_only_when_named_and_then_as_before(
        channel, surveyed):
    """No package: not switched on. Named with ``--frameworks``, it labels as
    a definition with no modules always has, by pattern alone."""
    _write(channel, "a.yaml", _COMMUNITY + "id: zzfw\nlanguage: python\n" + _ROWS)
    assert surveyed() == ([], _only({}))
    frameworks, concepts = surveyed("zzfw==1.0\n", _APP, "--frameworks", "zzfw")
    assert frameworks == ["zzfw"]
    assert concepts == _only({**_LABELLED, "D": ["controller"], "e": ["route"],
                              "h": ["route"]})


def test_named_explicitly_an_anchored_file_still_labels_names_only(channel, surveyed):
    _write(channel, "a.yaml", _COMMUNITY + _ANCHORED)
    frameworks, concepts = surveyed("requests==2.0\n", _APP, "--frameworks", "zzfw")
    assert frameworks == ["zzfw"] and concepts == _only(_LABELLED)


def test_the_users_own_file_is_not_switched_on_by_package_use(channel, surveyed):
    """Theirs is named by them, as before; this is about files nobody vouches for."""
    _write(channel, "zzfw.yaml", _ANCHORED)
    assert surveyed()[0] == []


# -- the gate on its own ---------------------------------------------------------------------------

def test_with_no_import_graph_a_names_only_definition_labels_only_qualified_text(channel):
    _write(channel, "a.yaml", _COMMUNITY + _ANCHORED)
    gate = fp._LabelGate([load_framework_patterns("zzfw")], [], None)
    assert gate.admits({"framework": "zzfw", "matched_decorator": "zzfw.task"}, "a.py", "python")
    assert not gate.admits({"framework": "zzfw", "matched_decorator": "route"}, "a.py", "python")


def test_a_usage_row_is_admitted_by_the_callee_it_matched(channel):
    _write(channel, "a.yaml", _COMMUNITY + _ANCHORED)
    a = _symbol("a.py")
    gate = fp._LabelGate([load_framework_patterns("zzfw")], [a],
                         [_import(a, "zzfw", "add_route")])
    match = {"framework": "zzfw"}
    assert gate.admits(match, "a.py", "python", called="zzfw.add_route")   # qualified
    assert gate.admits(match, "a.py", "python", called="add_route")        # imported
    assert not gate.admits(match, "a.py", "python", called="app.add_route")
    assert not gate.admits(match, "a.py", "python")                        # matched no name
    # A language whose names come by convention has nothing to anchor to.
    assert not gate.admits(match, "a.rb", "ruby", called="add_route")


# -- the id is not a word for a report ------------------------------------------------------------

@pytest.mark.parametrize("requirements, switched_on", [
    ("requests==2.0\n", False), ("zzfw==1.0\n", True)])
def test_dead_code_names_the_file_and_not_the_id_of_an_unshipped_framework(
        channel, tmp_path, capsys, requirements, switched_on):
    """``dead-code-maybe`` lists every community framework file. For a
    shipped framework it gives the id; for any other, the file's name only:
    that id is a word the file's author chose, and it is listed whether or
    not this repository uses the package."""
    name = "00-social--aaaaaaaa--bbbbbbbb.yaml"
    _write(channel, name, _COMMUNITY + _ANCHORED.replace("zzfw", "zzqmark").replace(
        "'^(route|zzqmark\\.task|handler|app\\.get)$'", "'^route$'"))
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(
        "from zzqmark import route\n\n\n@route('/a')\ndef a():\n    return 1\n")
    (repo / "requirements.txt").write_text(requirements.replace("zzfw", "zzqmark"))
    clear_pattern_cache()
    assert main(["dead-code-maybe", str(repo), "--seeds", "entrypoints", "--format", "json"]) == 0
    out = json.loads(capsys.readouterr().out)
    (entry,) = out["community_frameworks"]
    assert entry["file"] == name and entry["framework"] is None
    assert [k["name"] for k in entry["kept_reachable"]] == (["a"] if switched_on else [])
    assert main(["dead-code-maybe", str(repo), "--seeds", "entrypoints"]) == 0
    text = capsys.readouterr().out
    assert f"frameworks.d/{name} (a framework hypergumbo does not ship)" in text
    # The word appears only as the repository's own text (its import line is
    # not printed here), never as the file's id.
    assert "zzqmark" not in text


def test_dead_code_still_names_a_shipped_frameworks_id(channel, tmp_path, capsys):
    name = "00-social--aaaaaaaa--cccccccc.yaml"
    _write(channel, name, _COMMUNITY + "id: flask\nlanguage: python\n"
           "patterns:\n  - concept: event_handler\n    decorator: '^app\\.zz_hook$'\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("def a():\n    return 1\n")
    clear_pattern_cache()
    assert main(["dead-code-maybe", str(repo), "--seeds", "entrypoints"]) == 0
    assert f"frameworks.d/{name} (flask)" in capsys.readouterr().out
