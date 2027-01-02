# SPDX-License-Identifier: AGPL-3.0-or-later
"""The registered ``rust_analyzer`` analyzer: its registration, and where it reads the source.

How a run ends is every backend's: core's ``test_backend_runner``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.backend_runner import run_backend
from hypergumbo_core.pass_silence import NO_CANDIDATE_CONSTRUCT, UNREPORTED
from hypergumbo_lang_rust_analyzer import analyzer


class TestAnalyzerRegistration:
    def test_registered_with_expected_name_and_priority(self) -> None:
        """The @register_analyzer decorator must announce the analyzer."""
        # Importing the module triggers the decorator; assert the
        # registry entry is present with the expected name and priority.
        import hypergumbo_lang_rust_analyzer.analyzer
        _ = hypergumbo_lang_rust_analyzer.analyzer  # keep import alive
        from hypergumbo_core.analyze.registry import (
            _ANALYZER_REGISTRY,
        )
        assert "rust_analyzer" in _ANALYZER_REGISTRY
        entry = _ANALYZER_REGISTRY["rust_analyzer"]
        assert entry.priority == 45
        assert entry.name == "rust_analyzer"

    def test_declares_itself_as_the_scip_backend_for_rust(self) -> None:
        """ADR-0057 §10: ``rust`` and ``rust_analyzer`` are two backends for
        one language, so the registration declares ``languages=["rust"]``
        (omitted, it defaults to ``[name]`` and ``rust_analyzer`` would be a
        phantom language of its own) and ``backend="scip"``.
        (history: WI-juzig)"""
        import hypergumbo_lang_rust_analyzer.analyzer as _ra
        _ = _ra  # the decorator fired at import
        from hypergumbo_core.analyze.registry import _ANALYZER_REGISTRY
        entry = _ANALYZER_REGISTRY["rust_analyzer"]
        assert entry.languages == ["rust"]
        assert entry.backend == "scip"

    def test_declares_the_rest_of_the_producer_contract(self) -> None:
        """ADR-0057 §10 / WI-hohuh: the merge anchor (name as emitted — the
        SCIP descriptor name carries no ``::`` — over the identifier-token
        span rust-analyzer emits, INV-lodum) and ADR-0045 §5's
        ``executes_analysed_code`` (indexing runs ``build.rs``) live on the
        same registration, so the next backend cannot omit either."""
        import hypergumbo_lang_rust_analyzer.analyzer as _ra
        _ = _ra
        from hypergumbo_core.analyze.registry import (
            SPAN_ROLE_TOKEN,
            MergeAnchor,
            _ANALYZER_REGISTRY,
            as_emitted,
        )
        entry = _ANALYZER_REGISTRY["rust_analyzer"]
        assert entry.executes_analysed_code is True
        assert isinstance(entry.merge, MergeAnchor)
        assert entry.merge.span_role == SPAN_ROLE_TOKEN
        assert entry.merge.name_key is as_emitted
        assert entry.merge.authoritative_for == {}


def test_the_source_is_read_from_the_repository_wherever_the_run_was_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The index's paths are relative to the workspace. Read against the process's
    own directory, every file would be missing."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "lib.rs").write_bytes(b"fn f() {}")
    read: list = []

    def translate(_scip: bytes, source: Any, **_options: object) -> tuple:
        read.extend([source("src/lib.rs"), source("src/missing.rs")])
        return [], []

    monkeypatch.setattr(analyzer, "run_rust_analyzer_scip", lambda _root, *, cwd: b"")
    monkeypatch.setattr(analyzer, "translate_scip_to_hg", translate)
    monkeypatch.chdir(tmp_path)
    run_backend(analyzer.ARM, repo, gate=lambda _name, _root: True, log=lambda _m: None)
    assert read == [b"fn f() {}", None]


@pytest.mark.parametrize("source, silence", [
    ("crates/foo/src/lib.rs", UNREPORTED), ("README.md", NO_CANDIDATE_CONSTRUCT),
])
def test_rust_files_at_any_depth_are_what_it_expects_to_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, silence: str,
) -> None:
    path = tmp_path / source
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("fn main() {}\n")
    monkeypatch.setattr(analyzer, "run_rust_analyzer_scip", lambda _root, *, cwd: b"")
    result = run_backend(analyzer.ARM, tmp_path, gate=lambda _name, _root: True, log=lambda _m: None)
    assert result.run is not None and result.run.silence_reason == silence
