# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--scip-index`` with scip-java's index: the survey is the one the backend makes itself.

The project's build does not run, nobody is asked for it, and nothing says it runs.
"""
# covers: packages/hypergumbo-lang-scip-java/src/hypergumbo_lang_scip_java/analyzer.py
# covers: packages/hypergumbo-lang-scip-java/src/hypergumbo_lang_scip_java/gate.py
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import hypergumbo_core.scip_java_install as install
import hypergumbo_lang_scip_java.analyzer as analyzer
from helpers_supplied_index import copy_of, graph, left_out, refuse_launches, supplied_run, survey
from recorded_scip_java_0_14_2 import SAMPLES, sample_index_bytes, sample_root


def _launched(root: Path, data: bytes, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The survey in which the backend runs: its program gives the recorded bytes."""
    with monkeypatch.context() as patch:
        patch.setenv("HYPERGUMBO_SCIP_JAVA", "1")
        patch.setattr(install, "is_scip_java_available", lambda **_: True)
        patch.setattr(analyzer, "run_scip_java_index", lambda *_args, **_options: data)
        return survey(root)


@pytest.mark.parametrize("sample", SAMPLES)
def test_a_supplied_index_gives_the_graph_of_the_backend_s_own_run(
    sample: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = copy_of(sample_root(sample), tmp_path / "project")
    data = sample_index_bytes(sample)
    launched = _launched(root, data, monkeypatch)
    # Without the flag the graph is another one: the comparison can fail.
    assert graph(survey(root)) != graph(launched)
    index = tmp_path / "index.scip"
    index.write_bytes(data)
    refuse_launches(monkeypatch, "scip_java")
    assert "running the build" in capsys.readouterr().err
    supplied = survey(root, "--scip-index", str(index))
    assert graph(supplied) == graph(launched)
    run = supplied_run(supplied, "scip_java")
    assert run["nodes_emitted"] and not left_out(run)
    assert run["toolchain"]["supplied_index"].startswith("scip-java ")
    assert "running the build" not in capsys.readouterr().err
