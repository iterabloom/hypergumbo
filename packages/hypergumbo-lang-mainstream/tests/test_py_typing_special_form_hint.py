# SPDX-License-Identifier: AGPL-3.0-or-later
"""A typing special form names no receiver type.

``Any``, a bare ``Final`` or ``ClassVar``, and ``TypeAlias`` are special forms of
``typing`` (or ``typing_extensions``): they say "unknown type", "this name is not
rebound", "this is a class attribute", "this is an alias", never what the value
is. Resolved through its import binding like a class, such an annotation typed
the receiver as ``typing.Any`` / ``typing.Final``, so ``x.get()`` became a
``type_inferred`` call into ``typing.Any.get``: a confident, false target (191
such edges on hypergumbo's own map), and with an in-repo value
(``R: Final = Registry()``) the real ``Registry.lookup`` edge was lost.

So a special form gives no receiver hint, and an annotated assignment whose
annotation is one is typed from its VALUE, exactly as the same assignment
without the annotation. Real types are unchanged: ``pathlib.Path`` and the
abstract ``typing.Mapping`` still type their receivers.
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.py import analyze_python

REGISTRY = "class Registry:\n    def lookup(self):\n        return 1\n\n"


def _calls(root: Path, source: str, method: str) -> list:
    root.mkdir(parents=True, exist_ok=True)
    (root / "app.py").write_text(source)
    hits = [e for e in analyze_python(root).edges
            if e.edge_type == "calls" and e.dst.split(":")[-2].split(".")[-1] == method]
    assert hits, f"no call edge for {method}"  # reach first
    return hits


def _slot(edge) -> str:
    return edge.dst.split(":")[1]


@pytest.mark.parametrize("header,annotation", [
    ("from typing import Any", "Any"),
    ("import typing", "typing.Any"),
    ("from typing_extensions import Any", "Any"),
])
def test_a_parameter_annotated_any_has_no_receiver_type(
    tmp_path: Path, header: str, annotation: str,
) -> None:
    src = f"{header}\ndef h(x: {annotation}):\n    return x.foo()\n"
    (edge,) = _calls(tmp_path, src, "foo")
    assert not _slot(edge).startswith(("typing", "typing_extensions")), edge.dst


@pytest.mark.parametrize("form", ["Final", "ClassVar", "Any"])
def test_a_bare_special_form_on_an_assignment_names_no_type(tmp_path: Path, form: str) -> None:
    src = f"from typing import {form}\nX: {form} = {{'a': 1}}\nY = X.values()\n"
    (edge,) = _calls(tmp_path, src, "values")
    assert not _slot(edge).startswith("typing"), edge.dst


def test_a_type_alias_names_no_receiver_type(tmp_path: Path) -> None:
    src = "from typing import TypeAlias\nimport pathlib\nP: TypeAlias = pathlib.Path\nY = P.cwd()\n"
    (edge,) = _calls(tmp_path, src, "cwd")
    assert _slot(edge) != "typing.TypeAlias", edge.dst


@pytest.mark.parametrize("annotation", ["", ": Final", ": Any", ": ClassVar"])
def test_an_annotated_assignment_is_typed_from_its_value_like_a_plain_one(
    tmp_path: Path, annotation: str,
) -> None:
    """The plain assignment (no annotation) is the control: the call resolves
    to the in-repo method, and a special-form annotation must not change that."""
    header = "from typing import Any, ClassVar, Final\n"
    src = header + REGISTRY + f"R{annotation} = Registry()\nY = R.lookup()\n"
    (edge,) = _calls(tmp_path, src, "lookup")
    assert edge.dst.endswith(":Registry.lookup:method"), edge.dst


@pytest.mark.parametrize("header,annotation,slot", [
    ("import pathlib", "pathlib.Path", "pathlib.Path"),
    ("from typing import Mapping", "Mapping", "typing.Mapping"),
])
def test_a_real_type_still_types_the_receiver(
    tmp_path: Path, header: str, annotation: str, slot: str,
) -> None:
    src = f"{header}\ndef h(x: {annotation}):\n    return x.foo()\n"
    (edge,) = _calls(tmp_path, src, "foo")
    assert _slot(edge) == slot, edge.dst
