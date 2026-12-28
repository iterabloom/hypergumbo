# SPDX-License-Identifier: AGPL-3.0-or-later
"""No CI file counts the committed test manifest by a path prefix.

The manifest (``.ci/affected-tests.txt``) is SECTIONED: ``# ===
CHANGED_SOURCE_FILES ===`` then ``# === SELECTED_TESTS ===``. A ``grep -c``
keyed on ``^packages/`` or ``^tests/`` is not a section reader: it counts a
selection of root-level ``tests/...`` files as 0, counts the changed sources
(which also start with ``packages/``) as tests, and under ``|| echo 0`` prints
a second ``0`` when nothing matches.

The per-PR pipeline (``.woodpecker/woodpecker.yml``) counts the SELECTED_TESTS
section with ``wc -w``; that behaviour is pinned in
tests/test_ci_pytest_selection_gate.py. This file is the structural guard over
every CI file in the tree: none may reintroduce the path-prefix count.
"""

# covers: .github/workflows/*.yml, .woodpecker/*.yml
from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("path", sorted(
    [*(REPO_ROOT / ".github" / "workflows").glob("*.yml"),
     *(REPO_ROOT / ".woodpecker").glob("*.yml")],
    key=str,
), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_no_workflow_counts_the_manifest_by_path_prefix(path: Path) -> None:
    """No CI file counts the manifest with a `grep -c` keyed on a path prefix.

    Names the regression so a reintroduction reads as intent: a `grep -c` keyed
    on `^packages/` or `^tests/` against a manifest cannot count a sectioned
    selection.
    """
    offending = [
        f"{n}: {line.strip()}"
        for n, line in enumerate(path.read_text().splitlines(), 1)
        if not line.lstrip().startswith("#")  # a comment may NAME the old form
        and re.search(r"""grep\s+-c\s+["']\^(packages|tests)/""", line)
    ]
    assert not offending, (
        f"{path.name} counts a manifest by path prefix (WI-kabaf):\n"
        + "\n".join(offending)
    )
