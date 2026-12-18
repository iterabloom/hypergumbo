# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the memory-pressure guard in the analysis pipeline.

The guard reads the headroom ``memory_headroom.available_memory_mb`` gives
(the smaller of ``MemAvailable`` and a container's cgroup room, tested with
fake files in ``test_memory_headroom``), so these tests set that number."""
from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Optional
from unittest.mock import MagicMock, patch

import pytest

from hypergumbo_core.analyze import base
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    MemoryPressureError,
    TreeSitterAnalyzer,
    _check_memory_pressure,
)


def _headroom(mb: Optional[int]):
    return patch.object(base, "available_memory_mb", lambda: mb)


class TestCheckMemoryPressure:
    """Tests for _check_memory_pressure."""

    def test_no_error_when_memory_available(self) -> None:
        with _headroom(20000), patch.object(base, "_MIN_AVAILABLE_MB", 512):
            _check_memory_pressure()

    def test_raises_when_memory_low_and_says_where_and_how_to_change_it(self) -> None:
        with _headroom(97), patch.object(base, "_MIN_AVAILABLE_MB", 512):
            with pytest.raises(MemoryPressureError) as caught:
                _check_memory_pressure(pass_id="javascript", phase="pass 1/2 symbols",
                                       path="src/app.js")
        exc = caught.value
        assert (exc.available_mb, exc.threshold_mb) == (97, 512)
        assert (exc.pass_id, exc.phase, exc.path) == ("javascript", "pass 1/2 symbols", "src/app.js")
        message = str(exc)
        assert "97 MB" in message and "512 MB" in message
        assert "javascript" in message and "pass 1/2 symbols" in message
        assert "src/app.js" in message
        assert "HYPERGUMBO_MIN_MEMORY_MB" in message

    def test_a_cgroup_limit_is_what_the_guard_judges(self, tmp_path: Path) -> None:
        """Inside a container /proc/meminfo describes the host: the guard
        reads the cgroup's room when that is smaller."""
        meminfo = tmp_path / "meminfo"
        meminfo.write_text("MemAvailable:   20000000 kB\n")
        v2 = tmp_path / "v2"
        v2.mkdir()
        (v2 / "memory.max").write_text(str(1024 * 1024 * 1024))
        (v2 / "memory.current").write_text(str(900 * 1024 * 1024))
        from hypergumbo_core import memory_headroom

        def _fake() -> Optional[int]:
            return memory_headroom.available_memory_mb(meminfo, v2, tmp_path / "no-v1")

        with patch.object(base, "available_memory_mb", _fake), \
                patch.object(base, "_MIN_AVAILABLE_MB", 512):
            with pytest.raises(MemoryPressureError, match=r"\(124 MB\)"):
                _check_memory_pressure()

    def test_no_error_when_headroom_cannot_be_read(self) -> None:
        with _headroom(None), patch.object(base, "_MIN_AVAILABLE_MB", 512):
            _check_memory_pressure()

    def test_disabled_via_env(self) -> None:
        """No check when HYPERGUMBO_MIN_MEMORY_MB=0: nothing is even read."""
        reader = MagicMock(return_value=1)
        with patch.object(base, "available_memory_mb", reader), \
                patch.object(base, "_MIN_AVAILABLE_MB", 0):
            _check_memory_pressure()
        reader.assert_not_called()

    def test_is_memory_error_subclass(self) -> None:
        assert issubclass(MemoryPressureError, MemoryError)

    def test_the_message_stands_without_a_place(self) -> None:
        exc = MemoryPressureError(available_mb=10, threshold_mb=512)
        assert str(exc).startswith("Available memory (10 MB) is below")
        assert " in " not in str(exc).split(".")[0]


class _Stub(TreeSitterAnalyzer):
    lang = "stub"
    pass_id = "stub"
    pass_version = "test"
    file_patterns: ClassVar[list[str]] = ["*.stub"]
    grammar_module = "tree_sitter_stub"

    def _check_grammar_available(self) -> bool:
        return True

    def _create_parser(self) -> object:
        # The tree a shared walk could meet answers like an empty file, never
        # with another MagicMock (a walk over those does not end).
        parser = MagicMock()
        tree = MagicMock()
        tree.root_node.children = []
        tree.root_node.end_point = (0, 0)
        tree.root_node.has_error = False
        tree.root_node.named_descendant_for_point_range.return_value = None
        parser.parse.return_value = tree
        return parser

    def extract_symbols_from_file(self, tree, source, file_path, rel_path, run):  # type: ignore[override]
        return FileAnalysis()

    def extract_edges_from_file(self, *args, **kwargs):  # type: ignore[override]
        return []

    def extract_usage_contexts_from_file(self, *args, **kwargs):  # type: ignore[override]
        return []


@pytest.mark.parametrize("fail_on_call, phase", [(1, "pass 1/2 symbols"), (3, "pass 2/2 edges")])
def test_the_analyzer_loop_names_its_pass_phase_and_file(
    tmp_path: Path, fail_on_call: int, phase: str,
) -> None:
    """The guard runs between an analyzer's files in both passes, and the
    error it raises out of ``analyze`` names the pass, the phase and the
    file it was about to take (two files: calls 1-2 are Pass 1, 3-4 Pass 2)."""
    (tmp_path / "a.stub").write_text("x")
    (tmp_path / "b.stub").write_text("y")
    calls = {"n": 0}

    def _reader() -> int:
        calls["n"] += 1
        return 10 if calls["n"] == fail_on_call else 10_000

    with patch.object(base, "available_memory_mb", _reader), \
            patch.object(base, "_MIN_AVAILABLE_MB", 512):
        with pytest.raises(MemoryPressureError) as caught:
            _Stub().analyze(tmp_path)
    assert caught.value.pass_id == "stub"
    assert caught.value.phase == phase
    assert caught.value.path in ("a.stub", "b.stub")


def test_a_run_with_headroom_is_untouched(tmp_path: Path) -> None:
    (tmp_path / "a.stub").write_text("x")
    with _headroom(10_000), patch.object(base, "_MIN_AVAILABLE_MB", 512):
        result = _Stub().analyze(tmp_path)
    assert isinstance(result, AnalysisResult) and not result.skipped
