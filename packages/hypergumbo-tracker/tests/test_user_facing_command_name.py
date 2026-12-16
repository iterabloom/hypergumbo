# SPDX-License-Identifier: MPL-2.0
"""The tracker names its own command, ``htrac``, to the people and agents using it.

Two scopes, matching what reaches a user:

* every string literal in the package's source that is not a docstring
  (messages, generated text, suggestions), scanned with :mod:`ast` so a new
  message is covered without a new test; and
* the files ``htrac setup`` writes into a fresh repository.

Neither may name ``scripts/tracker`` (hypergumbo's own wrapper shim, absent
from an adopting repository) or quote a command as ``tracker <subcommand>``
(no such executable exists), nor link to Codeberg or the ``iterabloom``
organisation the project has left. The exceptions are listed with the reason
each one is allowed.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from unittest.mock import patch

import hypergumbo_tracker
from hypergumbo_tracker.setup import run_setup

_BANNED = ("codeberg", "iterabloom", "scripts/tracker")

#: A command quoted as ``tracker <subcommand>`` (in backticks or quotes).
_BARE_COMMAND = re.compile(r"""[`"']tracker [a-z]""")

#: (module, string) pairs allowed to name a banned word, and why.
_ALLOWED = {
    # The wrapper-shim check names the shim files it installs, which is what
    # they are called (installed only when the config asks for them).
    ("setup.py", "scripts/tracker: "),
    ("setup.py", "scripts/tracker-textconv: "),
    ("setup.py", "scripts/tracker and scripts/tracker-textconv found"),
    # The dormant Forgejo backend's fallback web base for a pull-request URL:
    # reached only when the API base has no http(s) host, which the base
    # detection never produces (it returns a URL or fails the preflight).
    ("sync.py", "https://codeberg.org"),
}


def _docstring_nodes(tree: ast.AST) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                found.add(id(body[0].value))
    return found


def test_package_strings_name_htrac() -> None:
    src = Path(hypergumbo_tracker.__file__).parent
    offenders: set[tuple[str, str]] = set()
    for path in sorted(src.glob("*.py")):
        tree = ast.parse(path.read_text())
        docstrings = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and (
                    any(word in node.value for word in _BANNED)
                    or _BARE_COMMAND.search(node.value)
                )
            ):
                offenders.add((path.name, node.value))
    assert offenders - _ALLOWED == set()
    # A stale exception is a claim nobody checks: each must still exist.
    assert _ALLOWED - offenders == set()


def test_setup_writes_no_hypergumbo_names(tmp_path: Path) -> None:
    repo = tmp_path / "adopter"
    repo.mkdir()
    with patch(
        "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
    ):
        run_setup(repo / ".agent", repo_root=repo, with_policy_template=True)
    written = [
        p for p in repo.rglob("*")
        if p.is_file() and "scripts" not in p.relative_to(repo).parts
    ]
    assert repo / "AGENTS.md" in written
    for path in written:
        text = path.read_text().lower()
        for word in _BANNED:
            assert word not in text, f"{path.relative_to(repo)} names {word!r}"
    assert "`htrac ready`" in (repo / "AGENTS.md").read_text()
