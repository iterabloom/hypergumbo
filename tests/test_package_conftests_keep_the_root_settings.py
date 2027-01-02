# SPDX-License-Identifier: AGPL-3.0-or-later
"""A package's conftest keeps every setting of the root fixture it hides.

pytest lets the nearer ``conftest.py`` win: a fixture a package defines under
the root one's name replaces it for that package's tests, without a word. What
only the root one sets is then not set there. ``HYPERGUMBO_FORCE_HEAVY`` was
lost that way in one package, whose surveys of small fixtures were refused
whenever something else on the machine had spoken for its memory.
"""
# covers: conftest.py, packages/*/tests/conftest.py
from __future__ import annotations

import ast
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _settings(conftest: Path) -> dict[str, set[str]]:
    """Each function of ``conftest`` with the variables it sets by ``setenv``."""
    return {
        function.name: {
            call.args[0].value for call in ast.walk(function)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            and call.func.attr == "setenv" and isinstance(call.args[0], ast.Constant)
        }
        for function in ast.parse(conftest.read_text(encoding="utf-8")).body
        if isinstance(function, ast.FunctionDef)
    }


def test_a_hidden_root_fixture_loses_no_setting() -> None:
    root = _settings(REPO / "conftest.py")
    assert "HYPERGUMBO_FORCE_HEAVY" in root["_hg_installed_backends_off_for_shared_setup"]
    lost = {
        (conftest.parents[1].name, name): sorted(root[name] - own)
        for conftest in sorted(REPO.glob("packages/*/tests/conftest.py"))
        for name, own in _settings(conftest).items()
        if root.get(name, set()) - own
    }
    assert lost == {}
