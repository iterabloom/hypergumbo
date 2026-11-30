# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/js_ts.py
"""A colon inside a typed parameter's decorator no longer cuts its hashed
signature (WI-jizos-tobuv, stable-id v21).

The names-first normalizer keeps a typed parameter's text after its first
``:`` as its type and drops what precedes it: the name, its marks, and a
parameter decorator (``@UploadedFile() file?: F`` hashes ``?F``). When the
decorator's ARGUMENTS hold a colon (``@Up(new P().v({ t: 'jpeg' })) file?:
F``, ``@Args({ name: 'id' }) id: string``, ``@Up('a:b') f: F``), the cut fell
inside the decorator: the decorator's tail and the parameter's own name were
hashed, so renaming the parameter or editing the decorator's argument moved
the callable's id.

A typed parameter's decorators are now left out of its hashed text, as the
cut already left out every decorator without a colon: such a callable hashes
what the same callable with a colon-free decorator hashes. An UNTYPED
parameter is hashed whole, decorator included, as it was.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.js_ts import analyze_javascript


def _id(root: Path, params: str, method: str = "m") -> str:
    """The stable id of method ``method`` of a class whose parameter list is
    ``params``, each case in its own directory under one file name."""
    root.mkdir(parents=True)
    (root / "a.ts").write_text(f"class C {{\n  {method}({params}) {{ return 1 }}\n}}\n")
    found = [s for s in analyze_javascript(root).symbols if s.name == f"C.{method}"]
    assert len(found) == 1 and found[0].stable_id, found  # reach
    return found[0].stable_id


CONTROL = "@Up() file?: F"

#: Each must hash as CONTROL does: the decorator is not the identity.
ALIKE = {
    "object-argument": "@Up(new P().v({ t: 'jpeg' })) file?: F",
    "object-argument-renamed": "@Up(new P().v({ t: 'jpeg' })) renamed?: F",
    "object-argument-edited": "@Up(new P().v({ t: 'png' })) file?: F",
    "string-argument": "@Up('a:b') file?: F",
    "two-decorators": "@A({ k: 1 }) @Up() file?: F",
    # what the hashed text rewrites inside a decorator is dropped with it
    "comment-and-regex-in-decorator": "@Up({ t: /a b/ /* : */ }) file?: F",
}


@pytest.mark.parametrize("case", sorted(ALIKE))
def test_decorator_colon_hashes_like_a_colon_free_decorator(tmp_path: Path, case: str) -> None:
    assert _id(tmp_path / case, ALIKE[case]) == _id(tmp_path / "control", CONTROL)


def test_what_stays_apart(tmp_path: Path) -> None:
    """The type, the optional mark and the parameter count are still hashed;
    an untyped parameter is hashed whole, decorator included."""
    control = _id(tmp_path / "control", CONTROL)
    assert _id(tmp_path / "type", "@Up({ t: 1 }) file?: G") != control
    assert _id(tmp_path / "required", "@Up({ t: 1 }) file: F") != control
    assert _id(tmp_path / "two", "@Up({ t: 1 }) file?: F, @Up() g: F") != control
    assert _id(tmp_path / "untyped-a", "@Up({ t: 'a' }) x") != _id(tmp_path / "untyped-b", "@Up({ t: 'b' }) x")


def test_constructor_parameter_property(tmp_path: Path) -> None:
    """A decorated constructor parameter property (``@Inject({ t: X })
    private readonly x: S``) hashes its type, as with a colon-free decorator."""
    a = _id(tmp_path / "a", "@Inject({ t: X }) private readonly x: S", "constructor")
    b = _id(tmp_path / "b", "@Inject() private readonly y: S", "constructor")
    assert a == b
