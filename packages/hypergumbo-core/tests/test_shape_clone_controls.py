# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/base.py
"""A shape covers a callable's body: two clones meet, a third body does not.

The shape census (``test_shape_census_gate.py``) shows WHETHER a language's
callables carry a ``shape_id``; it cannot show that the node an analyzer hands
over is the right one. A shape computed from a node that holds only the name
and the parameters would put every callable of one signature in one cluster.
So each language that gains shapes (WI-gifak, stage 3) gets a control here:
``fixtures/shape-controls/<language>/``, files holding three callables,

- ``alpha`` and ``beta``: one branching skeleton, different names and literals,
  which must carry ONE shape;
- ``gamma``: the same signature and a different body, which must carry ANOTHER.

Names are matched without case (``Alpha`` in Go) and without an arity
(``alpha/1`` in Erlang). The fixtures are copied out
of ``tests/`` first: the analysis skips a tree under a directory named
``tests`` or ``fixtures``. One pipeline run covers every language.

Every language stage 3 gives shapes gets its directory here in the same
change; the three seeded (C, Go, Python) are languages that carried shapes
before, and show the controls themselves work. Nothing yet REQUIRES a control
per shaped language: that is left to the census, which only counts.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from hypergumbo_core.analyze.registry import ensure_discovered
from hypergumbo_core.cli import run_behavior_map

CONTROLS = Path(__file__).resolve().parent / "fixtures" / "shape-controls"


def _bare_name(name: str) -> str:
    """``Demo.Alpha`` -> ``alpha``; Erlang's ``alpha/1`` -> ``alpha``."""
    return re.sub(r"/\d+$", "", name.rsplit(".", 1)[-1]).lower()


def control_languages() -> list[str]:
    """The languages with a control, by directory name."""
    return sorted(p.name for p in CONTROLS.iterdir() if p.is_dir())


@pytest.fixture(scope="module")
def control_nodes(tmp_path_factory) -> dict:
    """language -> {lowercased name -> [nodes]}, from one pipeline run."""
    ensure_discovered()
    root = tmp_path_factory.mktemp("shape-controls") / "corpus"
    shutil.copytree(CONTROLS, root)
    out = root.parent / "map.json"
    run_behavior_map(root, out_path=out, progress=False, include_docs=True)
    by_language: dict = {}
    for node in json.loads(out.read_text())["nodes"]:
        language = str(node.get("path", "")).split("/", 1)[0]
        name = _bare_name(str(node.get("name", "")))
        by_language.setdefault(language, {}).setdefault(name, []).append(node)
    return by_language


def test_there_are_controls() -> None:
    assert len(control_languages()) >= 3


@pytest.mark.parametrize("language", control_languages())
def test_two_clones_share_a_shape_and_a_third_body_does_not(
    language: str, control_nodes: dict,
) -> None:
    names = control_nodes.get(language, {})
    found = {}
    for name in ("alpha", "beta", "gamma"):
        callables = [n for n in names.get(name, [])
                     if n.get("kind") not in ("file", "variable", "field")]
        assert callables, f"{language}: no callable named {name} (reach)"
        assert all(n.get("shape_id") for n in callables), (
            f"{language}: {name} carries no shape_id: {callables}"
        )
        found[name] = {n["shape_id"] for n in callables}
    assert found["alpha"] == found["beta"], f"{language}: the two clones differ"
    assert found["gamma"].isdisjoint(found["alpha"]), (
        f"{language}: a different body has the clones' shape: the shape does "
        "not cover the body"
    )


def test_names_are_matched_without_case_qualifier_or_arity() -> None:
    assert [_bare_name(n) for n in ("Alpha", "Demo.beta", "gamma/1", "m.Gamma/12")] == [
        "alpha", "beta", "gamma", "gamma"]
