# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Lean model of three invariants describes this code, and was checked.

``packages/hypergumbo-social/formal`` holds a Lean model: a rounded count
never hides a lost true finding, a refused key changes nothing a reader sees,
a community row never makes a verdict cleaner. Lean checks the proofs. Lean
cannot check that the model is about this code, and CI has no Lean. These
tests are the two links Lean does not make.

THE MODEL NAMES WHAT THE CODE NAMES. The constants the model copies are read
from the Lean text and held equal to the code's: the 1-2-5 edges, the keys a
shared file may carry (every path of ``fields.FIELDS``), the boundaries, the
verdict order. A key added to the allowlist turns this red until the model's
list has it, which is the moment to ask whether the new key gives a row a
way to remove a finding.

THE TEXT IN THE REPOSITORY IS THE TEXT LEAN ACCEPTED. ``CHECKED.json`` is
written by ``scripts/check-formal-model`` after a clean build with the pinned
Lean, and holds the SHA-256 of every file of the model. The files here must
match it, so an edit to the model without a new check is seen by a run that
has no Lean.

Not shown here or anywhere: that core applies ADR-0061's rule to every key.
That is what ``test_community_rows_never_clean_a_verdict.py`` in core samples.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path

import pytest

from hypergumbo_core import function_summaries, io_boundary

from hypergumbo_social import evidence, fields

PKG = Path(__file__).resolve().parent.parent
MODEL = PKG / "formal"
REPO = PKG.parent.parent

_LIST = re.compile(r"^def (\w+) : List (?:String|Nat) :=\s*\[\n(.*?)^\]$", re.M | re.S)


def _lean(name: str) -> str:
    return (MODEL / "SocialInvariants" / name).read_text(encoding="utf-8")


def _lists(text: str) -> "dict[str, list[str]]":
    """Every ``def name : List String := [`` ... ``]`` of a Lean file, the
    strings in order. A list is written one string to a line and closed by a
    ``]`` alone on a line, because a key path can hold ``]``."""
    return {name: re.findall(r'"([^"]*)"', body) for name, body in _LIST.findall(text)}


def _paths(shape: fields.Shape, path: str = "") -> "list[str]":
    """The path of every value a shape allows: ``.key`` into a mapping with
    listed keys, ``[]`` into a list, ``{}`` into a mapping with free keys."""
    if isinstance(shape, fields.Keys):
        return [p for key, inner in shape.fields.items()
                for p in _paths(inner, f"{path}.{key}" if path else key)]
    if isinstance(shape, (fields.Rows, fields.OneOrMore)):
        return _paths(shape.item, path + "[]")
    if isinstance(shape, fields.Table):
        return _paths(shape.value, path + "{}")
    assert isinstance(shape, fields.Scalar), shape
    return [path]


#: family -> the Lean list that holds its key paths.
_FAMILY_LIST = {
    "frameworks": "frameworksKeys", "dataflow_patterns": "dataflowPatternsKeys",
    "library_signatures": "librarySignaturesKeys",
    "function_summaries": "functionSummariesKeys", "taint_sources": "taintSourcesKeys",
    "taint_sinks": "taintSinksKeys", "taint_sanitizers": "taintSanitizersKeys",
}


# -- the model names what the code names ----------------------------------------------

def test_the_model_lists_every_family_that_can_be_shared_in_the_code_s_order() -> None:
    text = _lean("Tiers.lean")
    block = text[text.index("def sharedKeys"):text.index("/-- `fields.check_fields`")]
    assert re.findall(r'\("(\w+)", (\w+)\)', block) == [
        (family, _FAMILY_LIST.get(family, "ioPrimitivesKeys")) for family in fields.FIELDS]


@pytest.mark.parametrize("family", sorted(_FAMILY_LIST))
def test_a_family_s_key_paths_are_the_allowlist_s(family: str) -> None:
    assert _lists(_lean("Tiers.lean"))[_FAMILY_LIST[family]] == _paths(fields.FIELDS[family])


def test_the_io_key_paths_are_the_allowlist_s() -> None:
    """Written in the model as the top level, the boundaries and one row's
    keys; put together here the way ``ioPrimitivesKeys`` puts them together."""
    lists = _lists(_lean("Tiers.lean"))
    assert lists["ioBoundaries"] == list(fields._BOUNDARIES)
    built = lists["ioPrimitivesTopKeys"] + [
        f"{boundary}[].{key}" for boundary in lists["ioBoundaries"]
        for key in lists["ioRowKeys"]]
    assert built == _paths(fields.FIELDS["io_primitives"])
    assert ('boundary ++ "[]." ++ key' in _lean("Tiers.lean"))


def test_the_count_the_model_checks_is_the_code_s() -> None:
    total = sum(len(_paths(shape)) for shape in fields.FIELDS.values())
    text = _lean("Tiers.lean")
    assert f"sum == {total}" in text and f"{total} key paths in {len(fields.FIELDS)} families" in text
    assert f"sharedKeys.length = {len(fields.FIELDS)}" in text


def test_the_walk_over_the_allowlist_reaches_every_kind_of_shape() -> None:
    """The comparison above is only as good as ``_paths``."""
    every = [p for shape in fields.FIELDS.values() for p in _paths(shape)]
    assert any(p.endswith("{}") for p in every) and any(p.endswith("[]") for p in every)
    assert any("{}[]." in p for p in every) and any("." not in p for p in every)
    for family, shape in fields.FIELDS.items():
        assert len(_paths(shape)) == len(set(_paths(shape))), family


def test_the_edges_are_the_code_s() -> None:
    assert [int(n) for n in re.findall(
        r"\d+", re.search(r"def edges : List Nat :=\s*\[([^\]]*)\]", _lean("Rounding.lean"))
        .group(1))] == list(evidence._EDGES)


@pytest.mark.parametrize("n", [0, 1, 2, 3, 19, 10000, 10001])
def test_the_ranges_the_model_evaluates_are_the_code_s(n: int) -> None:
    """Each ``example : bucket n = ⟨low, high⟩`` of the model, asked of the code."""
    found = re.search(rf"example : bucket {n} = ⟨(\d+), (none|some (\d+))⟩", _lean("Rounding.lean"))
    assert found, n
    high = None if found.group(2) == "none" else int(found.group(3))
    assert evidence.bucket(n) == [int(found.group(1)), high]


def test_the_verdict_order_is_the_one_core_s_test_states() -> None:
    names = _lists(_lean("Tiers.lean"))["verdictNames"]
    source = (REPO / "packages" / "hypergumbo-core" / "tests"
              / "test_community_rows_never_clean_a_verdict.py").read_text(encoding="utf-8")
    order = ast.literal_eval(re.search(r"^ORDER = (\{.*\})$", source, re.M).group(1))
    assert names == sorted(order, key=order.get) and len(names) == 4


@pytest.mark.parametrize("family,path,read_by", [
    ("io_primitives", "module_completeness", io_boundary._CATALOGUE_KEYS),
    ("io_primitives", "stdlib_module_completeness", io_boundary._CATALOGUE_KEYS),
    ("io_primitives", "stdlib_other", io_boundary._CATALOGUE_KEYS),
    ("function_summaries", "summaries[].sanitizes", function_summaries._ENTRY_KEYS),
])
def test_a_key_the_model_says_cannot_be_carried_is_one_core_reads(
        family: str, path: str, read_by: "frozenset[str]") -> None:
    """The model's ``#guard !carried`` lines are about real keys, not typos."""
    assert f'#guard !carried "{family}" ["{path}"]' in _lean("Tiers.lean")
    assert path.rpartition(".")[2] in read_by
    assert path not in _paths(fields.FIELDS[family])


def test_the_argument_count_key_is_one_core_reads() -> None:
    assert 'boundary ++ "[].requires_argument_count"' in _lean("Tiers.lean")
    assert "requires_argument_count" in io_boundary._ROW_KEYS
    assert not any(p.endswith("requires_argument_count")
                   for p in _paths(fields.FIELDS["io_primitives"]))


# -- the text here is the text Lean accepted -----------------------------------------

def _model_files() -> "list[Path]":
    found = [p for p in MODEL.rglob("*.lean") if ".lake" not in p.parts]
    return sorted(found + [MODEL / n for n in ("lakefile.toml", "lake-manifest.json",
                                               "lean-toolchain")])


def _stamp() -> "dict[str, object]":
    return json.loads((MODEL / "CHECKED.json").read_text(encoding="utf-8"))


def test_every_file_of_the_model_is_the_one_lean_accepted() -> None:
    now = {p.relative_to(MODEL).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
           for p in _model_files()}
    assert now == _stamp()["files"], (
        "the model changed since Lean last checked it: run scripts/check-formal-model "
        "--write where Lean is installed, and commit CHECKED.json")
    assert {"SocialInvariants/Rounding.lean", "SocialInvariants/Refused.lean",
            "SocialInvariants/Tiers.lean", "Audit.lean"} <= set(now)


def test_the_check_was_made_with_the_pinned_lean() -> None:
    pinned = (MODEL / "lean-toolchain").read_text(encoding="utf-8").strip()
    assert pinned == f"leanprover/lean4:v{_stamp()['lean']}"


def test_every_audited_theorem_rests_on_the_standard_axioms_only() -> None:
    theorems = _stamp()["theorems"]
    asked = re.findall(r"^#print axioms (\w+)$", (MODEL / "Audit.lean").read_text(
        encoding="utf-8"), re.M)
    assert sorted(asked) == sorted(theorems) and len(asked) >= 12
    for name, axioms in theorems.items():
        assert set(axioms) <= {"propext", "Classical.choice", "Quot.sound"}, name


@pytest.mark.parametrize("name", [
    "rounding_never_hides_a_lost_true_finding", "rounded_passes_only_where_exact_passes",
    "a_refused_key_changes_nothing", "nothing_refused_is_admitted",
    "community_rows_never_make_a_verdict_cleaner"])
def test_the_three_invariants_are_among_the_audited_theorems(name: str) -> None:
    assert name in _stamp()["theorems"]
    assert any(re.search(rf"^theorem {name}\b", _lean(f), re.M)
               for f in ("Rounding.lean", "Refused.lean", "Tiers.lean"))


def test_no_proof_is_left_open() -> None:
    for path in _model_files():
        if path.suffix == ".lean" and path.name != "Audit.lean":
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"\b(sorry|native_decide)\b|^\s*axiom\s", text, re.M), path.name


def test_the_model_is_not_in_the_wheel() -> None:
    from hypergumbo_core.profile import _load_toml

    build = _load_toml((PKG / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]
    assert build["build"]["targets"]["wheel"]["packages"] == ["src/hypergumbo_social"]
    assert MODEL.parent == PKG and not (PKG / "src" / "hypergumbo_social" / "formal").exists()
