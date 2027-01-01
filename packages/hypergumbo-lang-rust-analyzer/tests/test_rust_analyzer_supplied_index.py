# SPDX-License-Identifier: AGPL-3.0-or-later
"""``--scip-index`` with rust-analyzer's index: the survey is the one the backend makes itself.

No build script runs, nobody is asked, and the line that says one does is not printed.
"""
# covers: packages/hypergumbo-lang-rust-analyzer/src/hypergumbo_lang_rust_analyzer/analyzer.py
# covers: packages/hypergumbo-lang-rust-analyzer/src/hypergumbo_lang_rust_analyzer/gate.py
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import hypergumbo_core.rust_analyzer_install as install
import hypergumbo_lang_rust_analyzer.graceful_degrade as graceful_degrade
from hypergumbo_core import partial_install_warnings
from helpers_supplied_index import copy_of, graph, left_out, refuse_launches, supplied_run, survey
from recorded_rust_analyzer_1_94_0 import aardvark_dns_crate_root, aardvark_dns_index_bytes


def _launched(root: Path, data: bytes, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The survey in which the backend runs: its program gives the recorded bytes."""
    with monkeypatch.context() as patch:
        patch.setenv("HYPERGUMBO_RUST_ANALYZER", "1")
        patch.setattr(install, "is_rust_analyzer_available", lambda **_: True)
        patch.setattr(partial_install_warnings, "is_rust_analyzer_available", lambda **_: True)
        patch.setattr(graceful_degrade, "run_rust_analyzer_scip", lambda *_args, **_options: data)
        return survey(root)


def test_a_supplied_index_gives_the_graph_of_the_backend_s_own_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = copy_of(aardvark_dns_crate_root(), tmp_path / "project")
    data = aardvark_dns_index_bytes()
    launched = _launched(root, data, monkeypatch)
    # Without the flag the graph is another one: the comparison can fail.
    assert graph(survey(root)) != graph(launched)
    index = tmp_path / "index.scip"
    index.write_bytes(data)
    refuse_launches(monkeypatch, "rust_analyzer")
    assert "build.rs" in capsys.readouterr().err
    supplied = survey(root, "--scip-index", str(index))
    said = capsys.readouterr().err
    assert graph(supplied) == graph(launched)
    run = supplied_run(supplied, "rust_analyzer")
    assert run["nodes_emitted"] and not left_out(run)
    assert run["toolchain"]["supplied_index"].startswith("rust-analyzer ")
    assert "build.rs" not in said and "build script" not in said
