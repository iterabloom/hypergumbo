# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mypy ratchet's baseline names the mypy that measured it.

The baseline's counts are only comparable against the mypy that produced them,
so a bump must be a deliberate edit that carries its own ``--update-baseline``.

That the ratchet GATES merges is pinned where the gate runs, in
tests/test_smart_test_mypy_gate.py: the per-PR pipeline's ``mypy`` step
(``.woodpecker/woodpecker.yml``) runs ``--mode=strict``, does not ignore its
failure, and pins mypy to the baseline's minor; ``scripts/smart-test`` runs the
same check before pytest.

Named for the mapper: ``scripts/check-mypy-ratchet`` resolves to
``tests/test_check_mypy_ratchet*``, so editing the script selects this file.
"""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_baseline_records_the_instrument_that_measured_it() -> None:
    """A shrink-only baseline whose mypy can change under it is not a ratchet."""
    import json

    baseline = json.loads((REPO_ROOT / ".ci" / "mypy-strict-baseline.json").read_text())
    assert baseline.get("mypy_version"), (
        "the committed baseline records no mypy_version, so the ratchet cannot "
        "tell a code delta from a tooling delta"
    )
