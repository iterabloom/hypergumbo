# SPDX-License-Identifier: AGPL-3.0-or-later
"""A shared frameworks file for a framework hypergumbo does not ship is
anchored to the package it is about.

ADR-0069, "A pulled frameworks file is switched on by package use". Such a
file is a definition of its own, which core switches on for a project that
declares and imports its package. The owner's condition for that: a
mechanical check, at publish and at install, that the file can match only
names from the package it claims. Here: the file names its package, its id
is that package's name, its modules are that package's own, the record's
``applies_to`` names the same package, and it cannot ask for less evidence
than an import. Core then labels only names the code takes from those
modules (core's ``test_community_framework_by_package_use.py``).
"""

from __future__ import annotations

import json

import pytest

from hypergumbo_core.cli import main as core_main
from hypergumbo_social import cli
from hypergumbo_social.envelope import build_envelope
from hypergumbo_social.families import OverlayError, community_text, validate_overlay
from hypergumbo_social.paths import catalogue_home
from hypergumbo_social.publish import PublishError, prepare, write_to_dir

from social_helpers import clean_scan, new_identity, sample_overlay

ROWS = "patterns:\n  - concept: route\n    decorator: '^route$'\n"
ZZFW = [{"kind": "package", "ecosystem": "pypi", "name": "zzfw", "versions": ""}]
ANCHORED = ("id: zzfw\nlanguage: python\npackage: {ecosystem: pypi, name: zzfw}\n"
            "imports: [zzfw, zzfw.web]\n" + ROWS)


def _file(**change) -> str:
    """The anchored file with some top-level lines changed or dropped."""
    lines = {"id": "zzfw", "language": "python",
             "package": "{ecosystem: pypi, name: zzfw}", "imports": "[zzfw]", **change}
    return "".join(f"{key}: {value}\n" for key, value in lines.items()
                   if value is not None) + ROWS


@pytest.mark.parametrize("text, applies_to", [
    (sample_overlay("frameworks"), None),                       # a shipped id, as before
    (ANCHORED, ZZFW),
    (ANCHORED, None),                                           # no record to read
    (ANCHORED, [{"kind": "convention", "language": "python"}, *ZZFW]),
    # The record's condition may spell the name as its ecosystem allows.
    (_file(id="zz-fw", package="{ecosystem: pypi, name: zz-fw}", imports="[zz_fw.web]"),
     [{"kind": "package", "ecosystem": "pypi", "name": "ZZ_fw", "versions": ">=1"}]),
    (_file(id="'@zz/fw'", language="javascript",
           package="{ecosystem: npm, name: '@zz/fw'}", imports="['@zz/fw', '@zz/fw/web']"),
     [{"kind": "package", "ecosystem": "npm", "name": "@zz/fw", "versions": ""}]),
    (_file(id="zz-fw", language="rust", package="{ecosystem: cargo, name: zz-fw}",
           imports="['zz_fw::web']"),
     [{"kind": "package", "ecosystem": "cargo", "name": "zz_fw", "versions": ""}]),
    (_file(id="example.com/zz/fw", language="go",
           package="{ecosystem: go, name: example.com/zz/fw}",
           imports="[example.com/zz/fw/web]"),
     [{"kind": "package", "ecosystem": "go", "name": "example.com/zz/fw", "versions": ""}]),
])
def test_an_anchored_file_and_a_file_for_a_shipped_framework_are_taken(text, applies_to):
    validate_overlay("frameworks", text, applies_to=applies_to)


@pytest.mark.parametrize("text, applies_to, where", [
    (_file(package=None, imports=None), ZZFW, "package"),        # names no package
    (_file(imports=None), ZZFW, "imports"),                      # names no module
    (_file(imports="[]"), ZZFW, "imports"),
    (_file(id="other"), ZZFW, "id"),                             # the id is not the package
    # The name in one spelling, the one its ecosystem compares names by:
    # a file's author chooses which package, and nothing else about the word.
    (_file(id="Zzfw", package="{ecosystem: pypi, name: Zzfw}"), ZZFW, "package"),
    (_file(id="zz_fw", package="{ecosystem: pypi, name: zz_fw}", imports="[zz_fw]"),
     None, "package"),
    (_file(id="ZZFW"), ZZFW, "id"),
    (_file(imports="[zzfw, os]"), ZZFW, "imports"),              # a module of another package
    (_file(imports="[zzfwx]"), ZZFW, "imports"),                 # only begins alike
    (_file(imports="[zzfw/web]"), ZZFW, "imports"),              # another ecosystem's joiner
    (ANCHORED, [{"kind": "package", "ecosystem": "pypi", "name": "flask", "versions": ""}],
     "applies_to"),
    (ANCHORED, [{"kind": "package", "ecosystem": "npm", "name": "zzfw", "versions": ""}],
     "applies_to"),
    (ANCHORED, [{"kind": "convention", "language": "python"}], "applies_to"),
    (ANCHORED, [], "applies_to"),
    (_file(id="flask", package="{ecosystem: pypi, name: flask}", imports="[flask]"),
     None, "package"),                                           # shipped: adds rows only
    (_file(id="flask", package=None, imports="[os]"), None, "imports"),
    (_file(id="chi", package="{ecosystem: go, name: chi}", imports="[chi]"), None, "id"),
    (_file(id="naming-conventions", package="{ecosystem: pypi, name: naming-conventions}",
           imports="[naming_conventions]"), None, "id"),
])
def test_a_file_that_is_not_anchored_is_refused(text, applies_to, where):
    with pytest.raises(OverlayError) as refused:
        validate_overlay("frameworks", text, applies_to=applies_to)
    message = str(refused.value)
    assert f"(not-anchored) at {where}:" in message
    assert "zzfw" not in message and "flask" not in message  # nothing of the file


@pytest.mark.parametrize("text", [
    "language: python\npatterns: []\n",      # says nothing of what it is for
    _file(id=None),                            # names a package and no id
])
def test_a_file_with_no_id_is_refused_and_not_as_unanchored(text):
    """It does not say what it is for at all: the refusal is the one a file
    with no id always got, in the family's own words."""
    with pytest.raises(OverlayError) as refused:
        validate_overlay("frameworks", text, applies_to=ZZFW)
    assert "not-anchored" not in str(refused.value)
    assert "zzfw" not in str(refused.value)


@pytest.mark.parametrize("text, code", [
    (_file(package="{ecosystem: maven, name: zzfw}"), "bad-shape"),   # names no module
    (_file(package="{ecosystem: packagist, name: zzfw}"), "bad-shape"),
    (_file(package="{name: zzfw}"), "not-anchored"),
    (_file(package="{ecosystem: pypi, name: zzfw, extra: x}"), "unlisted-key"),
    (_file(package="zzfw"), "bad-shape"),
    (_file(imports="zzfw"), "bad-shape"),
    (_file(evidence="dependency"), "unlisted-key"),              # cannot ask for less
    (_file(evidence="import"), "unlisted-key"),
])
def test_the_shape_of_the_anchor_is_fixed(text, code):
    with pytest.raises(OverlayError) as refused:
        validate_overlay("frameworks", text, applies_to=ZZFW)
    assert f"({code})" in str(refused.value)


# -- at publish and at install ---------------------------------------------------------

def test_publish_refuses_a_file_whose_record_names_another_package(tmp_path):
    overlay = tmp_path / "zzfw.yaml"
    overlay.write_text(ANCHORED)
    author = new_identity()
    with pytest.raises((PublishError, OverlayError)) as refused:
        prepare(author, "frameworks", overlay, scan=clean_scan, applies_to=[
            {"kind": "package", "ecosystem": "pypi", "name": "flask", "versions": ""}])
    assert "not-anchored" in str(refused.value) and "applies_to" in str(refused.value)
    # Control: with the record naming the file's package, it is signed.
    envelope = prepare(author, "frameworks", overlay, scan=clean_scan, applies_to=ZZFW)
    assert envelope["family"] == "frameworks"


def test_install_refuses_a_record_whose_conditions_do_not_name_the_package():
    """A record is signed by whoever made it, with any conditions they
    chose: the check is made again where the file is installed."""
    with pytest.raises(OverlayError) as refused:
        community_text("frameworks", ANCHORED,
                       [{"kind": "convention", "language": "python"}])
    assert "(not-anchored) at applies_to" in str(refused.value)
    assert "\nprovenance: community\n" in community_text("frameworks", ANCHORED, ZZFW)


@pytest.fixture
def pulled(xdg, capsys, tmp_path, monkeypatch):
    for name in ("DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    for backend in ("RUST_ANALYZER", "SCIP_PYTHON", "SCIP_TYPESCRIPT", "SCIP_JAVA"):
        monkeypatch.setenv(f"HYPERGUMBO_{backend}", "0")
    made = iter(range(100))

    def go(text, applies_to):
        author = new_identity()
        root = tmp_path / f"mirror{next(made)}"
        write_to_dir(build_envelope(author, "frameworks", text, applies_to=list(applies_to),
                                    parents=["ab" * 32]), root)
        assert cli.main(["follow", author.public_key_hex]) == 0
        capsys.readouterr()
        assert cli.main(["pull", "--from-dir", str(root)]) == 0
        said = capsys.readouterr()
        return (sorted(p.name for p in catalogue_home().rglob("00-social--*")),
                said.out + said.err)
    return go


def test_pull_installs_the_anchored_file_and_rejects_the_other(pulled):
    installed, said = pulled(ANCHORED, [{"kind": "convention", "language": "python"}])
    assert installed == [] and "not-anchored" in said and "1 rejected" in said
    installed, said = pulled(ANCHORED, ZZFW)
    assert len(installed) == 1 and "1 installed" in said


_APP = (
    "import zzfw\nfrom zzfw import route\nfrom other import mark\n\n\n"
    "@route('/a')\ndef a():\n    return 1\n\n\n"
    "app = zzfw.App()\n\n\n@app.route('/b')\ndef b():\n    return 2\n\n\n"
    "@mark\ndef c():\n    return 3\n")


def _concepts(tmp_path, capsys, requirements: str) -> "tuple[list[str], dict[str, list[str]]]":
    repo = tmp_path / f"repo-{abs(hash(requirements))}"
    repo.mkdir()
    (repo / "app.py").write_text(_APP)
    (repo / "requirements.txt").write_text(requirements)
    out = repo.parent / f"{repo.name}.json"
    core_main(["survey", str(repo), "--out", str(out)])
    capsys.readouterr()
    survey = json.loads(out.read_text())
    return survey["profile"]["frameworks"], {
        node["name"]: [c["concept"] for c in (node.get("meta") or {}).get("concepts", [])]
        for node in survey["nodes"] if node.get("kind") == "function"}


def test_a_pulled_file_is_switched_on_only_by_a_project_that_uses_its_package(
        pulled, tmp_path, capsys):
    """Through to the analysis: wide rows, and still only the package's names."""
    wide = ANCHORED.replace("'^route$'", "'^.*$'")
    assert len(pulled(wide, ZZFW)[0]) == 1
    frameworks, concepts = _concepts(tmp_path, capsys, "zzfw==1.0\n")
    assert frameworks == ["zzfw"]
    # ``route`` is imported from the package; ``app.route`` is a value's
    # attribute and ``mark`` another package's name: neither is labelled.
    assert concepts == {"a": ["route"], "b": [], "c": []}
    frameworks, concepts = _concepts(tmp_path, capsys, "requests==2.0\n")
    assert frameworks == [] and concepts == {"a": [], "b": [], "c": []}
