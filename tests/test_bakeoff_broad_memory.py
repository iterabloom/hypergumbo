# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/bakeoff-broad`` skips a repository that hypergumbo itself would
refuse, in hypergumbo's own words (WI-dulon).

The estimate is core's, so the script keeps no figures of its own. One file for
each script, so that the top-level test map selects it by name."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

from hypergumbo_core import memory_headroom

SCRIPTS = Path(__file__).parent.parent / "scripts"
SCRIPT = "bakeoff-broad"


def _load(name: str) -> ModuleType:
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(SCRIPTS / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module  # the scripts' dataclasses look it up
    loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _its_own_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("HYPERGUMBO_FORCE_HEAVY", raising=False)
    monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 512)
    for backend in ("RUST_ANALYZER", "SCIP_GO", "SCIP_JAVA", "SCIP_PYTHON", "SCIP_TYPESCRIPT"):
        monkeypatch.setenv(f"HYPERGUMBO_{backend}", "0")


def test_a_repository_that_would_not_fit_is_skipped_with_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "big.py").write_text("# x\n" * 1_250_000)  # 500 MB by the estimate
    check = _load(SCRIPT).check_memory_before_analysis

    monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: 2512)
    why, snapshot = check("repo", str(tmp_path / "repo"))
    assert why is None
    assert (snapshot["estimated_need_mb"], snapshot["room_mb"]) == (500, 2000)

    monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: 912)
    why, snapshot = check("repo", str(tmp_path / "repo"))
    assert why is not None and why.startswith("Skipping repo: This run has") and "400 MB" in why
    assert snapshot["chance_of_running_out"] >= 0.1

    monkeypatch.setenv("HYPERGUMBO_FORCE_HEAVY", "1")
    assert check("repo", str(tmp_path / "repo"))[0] is None
