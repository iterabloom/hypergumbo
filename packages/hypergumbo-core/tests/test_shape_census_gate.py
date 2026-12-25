# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/commands/repeat_finder.py, packages/hypergumbo-core/src/hypergumbo_core/commands/survey.py
"""Which callables of each language carry no ``shape_id`` (WI-gifak, stage 1).

``repeat-finder`` compares the nodes :func:`hypergumbo_core.cli._repeat_compares`
admits (classes, functions, methods, and every node carrying a complexity
figure) and can find a clone only among those with a ``shape_id``. An analyzer
that gives its callables none makes its language invisible to the command; the
command now says so at run time (``no_shape_groups``), and this gate says so
for every registered language, before anyone runs it.

HOW. The corpus is the stable-id floor gate's: one fixture per registered
language (``test_stable_id_floor_gate.CASES``), run through the full pipeline
once per session and shared with that gate (``build_once``, same key, same
builder). :func:`shape_census` counts, per ``(language, kind)``, the compared
nodes with no ``shape_id``; the count is held against the ``no_shape`` section
of ``.ci/stable-id-floor-baseline.json`` by the floor gate's own ratchet
(:func:`census_breaches`): a count above its baseline (an analyzer that lost its
shapes, or a new one added without them) fails, and so does one below it (a
language that gained shapes must ratchet its line down in the same change).

WHY A NULL MAY BE RIGHT. A shape is a hash of parsed code structure (spec §6
``shape_id``). A callable gets one when its analyzer holds a parse tree of its
BODY, and honestly gets none when (i) the declaration has no body, (ii) the
analyzer has no parse tree, or (iii) the grammar gives the body as one opaque
node (WI-gifak, stage 4 decisions). :data:`NO_SHAPE_REASONS` names such cells,
each with its reason; every other cell of the baseline would be work not
yet done, and since stage 3 there is none: every live cell has a reason.

THE SPEC'S COVERAGE BULLET (§6 ``shape_id``, "Coverage") names the languages
that carry a shape and those whose callables carry none, with four counts,
from this same corpus. All are checked against the live run here, so the two
cannot drift.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Iterable

import pytest

from hypergumbo_core.cli import _repeat_compares
from hypergumbo_core.identity_schemes import SHAPE_ID_PREFIX
from test_stable_id_floor_gate import (
    BASELINE_PATH,
    _build_runs,
    _fixture_nodes,
    census_breaches,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
SPEC_PATH = REPO_ROOT / "docs" / "hypergumbo-spec.md"

NO_SHAPE = "no_shape"
#: What a growth of the census asks for.
REMEDY = ("The analyzer must hand the callable's node over (FileAnalysis.add_symbol) "
          "so the shared shape step can hash it.")

#: The three reasons a compared node may honestly carry no shape.
BODYLESS = "no body"
NO_TREE = "no parse tree"
OPAQUE_BODY = "opaque body"

#: ``(language, kind)`` cells whose nodes carry no shape ON PURPOSE, each with
#: one of the three reasons first, then why. A cell here must be a live
#: ``no_shape`` cell (a stale reason fails), and every live cell must be here
#: (:func:`test_every_cell_without_a_shape_has_a_reason`). Decisions D3-D8 of
#: WI-gifak's stage 4 note, and the stage-3 workers' findings.
NO_SHAPE_REASONS: dict[tuple[str, str], str] = {
    ("gnuplot", "function"): (
        f"{NO_TREE}: line patterns only, and no gnuplot grammar on PyPI; a "
        "function is one expression line (D3)"),
    ("mermaid", "class"): (
        f"{NO_TREE}: a class of a class diagram is not code, and the analyzer "
        "reads line patterns (D4)"),
    ("proto", "method"): (
        f"{BODYLESS}: an rpc holds a name and two message types; a shape "
        "would put every unary rpc of a repository in one cluster (D5)"),
    ("thrift", "function"): (
        f"{BODYLESS}: a service function holds a name and type names (D5)"),
    ("ipdl", "method"): (
        f"{BODYLESS}: an IPDL message holds a name and type names (D5)"),
    ("webidl", "method"): (
        f"{BODYLESS}: an operation holds a name and type names (D5)"),
    ("xpidl", "method"): (
        f"{BODYLESS}: an interface method holds a name and type names (D5)"),
    ("capnp", "method"): (
        f"{BODYLESS}: an interface method holds a name and type names (D5)"),
    ("agda", "function"): (
        f"{BODYLESS}: a data constructor, postulate or primitive is a type "
        "signature with no clauses (D8)"),
    ("cpp", "class"): (
        f"{NO_TREE}: the class an interface definition generates (PFooParent "
        "from PFoo.ipdl, nsIFoo from nsIFoo.idl), minted from the definition; a written class is shaped"),
    ("cpp", "method"): (
        f"{BODYLESS}: a pure virtual declaration (virtual ... = 0;)"),
    ("dart", "constructor"): (
        f"{BODYLESS}: a constructor declared with no body (Mod();)"),
    ("fsharp", "method"): (
        f"{BODYLESS}: an abstract slot (member_signature)"),
    ("haskell", "class"): (
        f"{BODYLESS}: a type class of method signatures alone (a class with "
        "a default method is shaped)"),
    ("julia", "function"): (
        f"{BODYLESS}: a zero-method generic function (function f end)"),
    ("purescript", "class"): (
        f"{BODYLESS}: a PureScript class body holds only signatures"),
    ("purescript", "function"): (
        f"{BODYLESS}: a class member's type signature (functions with "
        "equations are shaped)"),
    ("python", "class"): (
        f"{NO_TREE}: the gRPC linker's servicer marker node, minted from a "
        "text pattern over a class the analyzer already shapes (WI-zazaz)"),
    ("python", "function"): (
        f"{NO_TREE}: the gRPC linker's stub marker node, minted from a text "
        "pattern over a function the analyzer already shapes (WI-zazaz)"),
    ("makefile", "function"): (
        f"{OPAQUE_BODY}: a define parses as define_directive (word, raw_text), "
        "so every define would share one shape (D6)"),
}


def shape_census(records: Iterable[Any]) -> dict:
    """``{language: {kind: {"no_shape": n}}}`` over the compared nodes.

    Only cells with ``n > 0``: a language whose compared nodes all carry a
    shape has no line. A node with no language is counted under ``"None"``
    (a JSON key), so it is seen, not dropped.
    """
    counts: Counter = Counter()
    for node in records:
        if _repeat_compares(node) and not node.get("shape_id"):
            counts[(str(node.get("language")), str(node.get("kind")))] += 1
    census: dict = {}
    for (language, kind), n in sorted(counts.items()):
        census.setdefault(language, {}).setdefault(kind, {})[NO_SHAPE] = n
    return census


def _sym(language: str, kind: str, shape_id: str | None, cc: int | None = 2) -> dict:
    return {"language": language, "kind": kind, "shape_id": shape_id,
            "cyclomatic_complexity": cc}


# -- unit ----------------------------------------------------------------------


def test_the_census_counts_compared_nodes_without_a_shape() -> None:
    records = [
        _sym("elixir", "function", None), _sym("elixir", "function", None),
        _sym("elixir", "class", None, cc=None),
        _sym("go", "function", f"{SHAPE_ID_PREFIX}0000000000000000"),
        _sym("swift", "property", None, cc=None),  # not compared: no figure
        {**_sym("javascript", "function", None), "protocol_origin": "http"},
    ]
    assert shape_census(records) == {
        "elixir": {"class": {NO_SHAPE: 1}, "function": {NO_SHAPE: 2}},
    }


def test_the_ratchet_fails_on_growth_and_on_a_stale_line() -> None:
    baseline = {"elixir": {"function": {NO_SHAPE: 2}}}
    assert census_breaches({"elixir": {"function": {NO_SHAPE: 3}}}, baseline, (NO_SHAPE,), REMEDY)
    assert census_breaches({}, baseline, (NO_SHAPE,), REMEDY)
    assert census_breaches(baseline, baseline, (NO_SHAPE,), REMEDY) == []


# -- live: the corpus ------------------------------------------------------------


@pytest.fixture(scope="module")
def runs(tmp_path_factory, build_once) -> dict:
    """The floor gate's runs, built once per session for both gates."""
    return build_once("stable-id-floor-runs", lambda: _build_runs(tmp_path_factory))


def _baseline() -> dict:
    return json.loads(BASELINE_PATH.read_text())[NO_SHAPE]


def test_the_shape_census_matches_its_baseline(runs) -> None:
    live = shape_census(_fixture_nodes(runs, "with"))
    breaches = census_breaches(live, _baseline(), (NO_SHAPE,), REMEDY)
    assert breaches == [], (
        "shape census (WI-gifak) breached:\n  " + "\n  ".join(breaches)
        + f"\nLive census for {BASELINE_PATH.name} '{NO_SHAPE}':\n"
        + json.dumps(live, indent=2, sort_keys=True)
    )


def test_every_stated_reason_is_a_live_cell_and_names_one_of_the_three(runs) -> None:
    live = shape_census(_fixture_nodes(runs, "with"))
    stale = [cell for cell in NO_SHAPE_REASONS
             if NO_SHAPE not in live.get(cell[0], {}).get(cell[1], {})]
    assert stale == [], f"reasons for cells that now carry a shape: {stale}"
    unnamed = [cell for cell, why in NO_SHAPE_REASONS.items()
               if not why.startswith((BODYLESS, NO_TREE, OPAQUE_BODY))]
    assert unnamed == []


def test_every_cell_without_a_shape_has_a_reason(runs) -> None:
    """Stage 3 left no callable unshaped without a reason: a new cell (an
    analyzer that stops handing its nodes over, or a new language) fails here
    until its analyzer gives it shapes or the cell is named with a reason."""
    live = shape_census(_fixture_nodes(runs, "with"))
    cells = {(language, kind) for language, kinds in live.items() for kind in kinds}
    assert cells - set(NO_SHAPE_REASONS) == set(), (
        "cells with no shape and no reason: "
        f"{sorted(cells - set(NO_SHAPE_REASONS))}. {REMEDY}"
    )


def _spec_coverage_bullet() -> str:
    text = SPEC_PATH.read_text()
    match = re.search(r"^  - Coverage: .*$", text, re.MULTILINE)
    assert match, "spec §6 shape_id has no Coverage bullet"
    return match.group(0)


def _languages_with_callables_and_no_shape(nodes: list) -> set[str]:
    """Languages emitting a function, method or constructor in the corpus and
    carrying a shape on NO symbol: the spec bullet's second list."""
    return _callable_languages(nodes) - _shaped_languages(nodes)


def _callable_languages(nodes: list) -> set[str]:
    return {n.get("language") for n in nodes
            if n.get("kind") in ("function", "method", "constructor")
            and not n.get("protocol_origin") and n.get("language")}


def _shaped_languages(nodes: list) -> set[str]:
    return {n.get("language") for n in nodes if n.get("shape_id") and n.get("language")}


_ID_LIST = r"`[a-z0-9_]+`(?:, `[a-z0-9_]+`)*"


def _spec_list(bullet: str, lead: str) -> list[str]:
    """The backticked ids after ``lead``, up to the full stop that ends them.

    The whole span must be ids and ", " separators: a name written without
    backticks is not skipped, it fails the match."""
    match = re.search(re.escape(lead) + r" (" + _ID_LIST + r")\.", bullet)
    assert match, f"the Coverage bullet must list the languages, backticked, after {lead!r}"
    return re.findall(r"`([a-z0-9_]+)`", match.group(1))


def test_the_spec_names_exactly_the_languages_the_corpus_shows(runs) -> None:
    bullet = _spec_coverage_bullet()
    nodes = _fixture_nodes(runs, "with")
    shaped, callable_ = _shaped_languages(nodes), _callable_languages(nodes)
    unshaped = callable_ - shaped
    for lead, live in (("carry a `shape_id` on some symbol:", shaped),
                       ("carry none on any symbol:", unshaped)):
        named = _spec_list(bullet, lead)
        assert len(named) == len(set(named)), f"a language listed twice after {lead!r}"
        assert set(named) == live, (
            f"after {lead!r} the spec lists but the corpus contradicts: "
            f"{sorted(set(named) - live)}; the corpus shows but the spec omits: "
            f"{sorted(live - set(named))}"
        )
    counts = re.search(
        r"(\d+) languages carry a `shape_id` on some symbol: .*?(\d+) languages emit a "
        r"`function`, `method` or `constructor`; (\d+) of them are among those .*?"
        r"the other (\d+) carry none on any symbol", bullet)
    assert counts, "the Coverage bullet's four counts are not where the test reads them"
    assert [int(c) for c in counts.groups()] == [
        len(shaped), len(callable_), len(callable_ & shaped), len(unshaped)]


def test_a_name_without_backticks_fails_the_list_match() -> None:
    with pytest.raises(AssertionError):
        _spec_list("carry none on any symbol: `zig`, Kotlin.", "carry none on any symbol:")
    assert _spec_list("carry none on any symbol: `zig`, `nix`.",
                      "carry none on any symbol:") == ["zig", "nix"]
