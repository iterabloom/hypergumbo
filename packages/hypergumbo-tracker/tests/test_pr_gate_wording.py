# SPDX-License-Identifier: MPL-2.0
"""Messages about an in-flight pull request speak of the gate file.

``.git/PR_PENDING`` is a file any tool may write while its pull request is in
flight; hypergumbo's ``auto-pr`` script is one writer. A message (any string
literal that is not a docstring) names ``auto-pr`` only as that writer.
"""
from __future__ import annotations

import ast
from pathlib import Path

import hypergumbo_tracker
from test_user_facing_command_name import _docstring_nodes

#: The phrases allowed to name auto-pr: each says it is a writer of the file.
_AS_WRITER = ("hypergumbo's auto-pr writes it", "(auto-pr does)")


def test_auto_pr_is_named_only_as_the_gate_file_s_writer() -> None:
    src = Path(hypergumbo_tracker.__file__).parent
    found: list[tuple[str, str]] = []
    for path in sorted(src.glob("*.py")):
        tree = ast.parse(path.read_text())
        docstrings = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and "auto-pr" in node.value
            ):
                found.append((path.name, node.value))
    assert found, "the gate file's description names its writer"
    offenders = [
        (name, text) for name, text in found
        if not any(phrase in text for phrase in _AS_WRITER)
    ]
    assert offenders == []
