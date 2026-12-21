# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/security_help.py
"""The documents ``verify-claims --show`` prints are the ones under ``docs/``.

Two prose documents ship inside the package so that a ``pip install`` can
read them (``hypergumbo_core/security_docs/``). Each is a copy of a file
under ``docs/``, and a copy drifts unless something holds it: edit the file
under ``docs/``, then copy it over the packaged one.
"""

from __future__ import annotations

from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_SHIPPED = (
    _ROOT / "packages" / "hypergumbo-core" / "src" / "hypergumbo_core"
    / "security_docs"
)
_COPIES = {
    "generic-taint-claims.yaml": _ROOT / "docs" / "example-claims",
    "VERIFY-CLAIMS-SCOPE.md": _ROOT / "docs",
}


@pytest.mark.parametrize("name", sorted(_COPIES))
def test_the_shipped_copy_is_the_docs_file(name: str) -> None:
    assert (_SHIPPED / name).read_bytes() == (_COPIES[name] / name).read_bytes(), (
        f"docs copy of {name} changed: cp {_COPIES[name] / name} {_SHIPPED / name}"
    )


def test_nothing_else_is_shipped_there() -> None:
    assert sorted(path.name for path in _SHIPPED.iterdir()) == sorted(_COPIES)
