# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the memory-pressure guard (``memory_headroom.check_memory_pressure``).

The guard reads the headroom ``memory_headroom.available_memory_mb`` gives
(the smaller of ``MemAvailable`` and a container's cgroup room, tested with
fake files in ``test_memory_headroom``), so these tests set that number.
That every analyzer's loop reaches it: ``test_memory_guard_every_analyzer``."""
from __future__ import annotations

from pathlib import Path
from typing import ClassVar, Optional
from unittest.mock import MagicMock, patch

import pytest

from hypergumbo_core import memory_headroom
from hypergumbo_core.analyze import base
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    MemoryPressureError,
    TreeSitterAnalyzer,
    _check_memory_pressure,
)


def _headroom(mb: Optional[int]):
    return patch.object(memory_headroom, "available_memory_mb", lambda: mb)


@pytest.fixture(autouse=True)
def _no_standing_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(memory_headroom, "_standing", None)


class TestCheckMemoryPressure:
    """Tests for _check_memory_pressure."""

    def test_no_error_when_memory_available(self) -> None:
        with _headroom(20000), patch.object(memory_headroom, "MIN_AVAILABLE_MB", 512):
            _check_memory_pressure()

    def test_raises_when_memory_low_and_says_where_and_how_to_change_it(self) -> None:
        with _headroom(97), patch.object(memory_headroom, "MIN_AVAILABLE_MB", 512):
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
        real = memory_headroom.available_memory_mb

        def _fake() -> Optional[int]:
            return real(meminfo, v2, tmp_path / "no-v1")

        with patch.object(memory_headroom, "available_memory_mb", _fake), \
                patch.object(memory_headroom, "MIN_AVAILABLE_MB", 512):
            with pytest.raises(MemoryPressureError, match=r"\(124 MB\)"):
                _check_memory_pressure()

    def test_no_error_when_headroom_cannot_be_read(self) -> None:
        with _headroom(None), patch.object(memory_headroom, "MIN_AVAILABLE_MB", 512):
            _check_memory_pressure()

    def test_disabled_via_env(self) -> None:
        """No check when HYPERGUMBO_MIN_MEMORY_MB=0: nothing is even read."""
        reader = MagicMock(return_value=1)
        with patch.object(memory_headroom, "available_memory_mb", reader), \
                patch.object(memory_headroom, "MIN_AVAILABLE_MB", 0):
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


@pytest.mark.parametrize("phase", ["pass 1/2 symbols", "pass 2/2 edges"])
def test_the_analyzer_loop_names_its_pass_phase_and_file(
    tmp_path: Path, phase: str,
) -> None:
    """The shared loop calls the guard between files in both passes, with the
    pass, the phase and the file it is about to take, which the error names."""
    (tmp_path / "a.stub").write_text("x")
    (tmp_path / "b.stub").write_text("y")
    seen: list[tuple[str, str, str]] = []

    def _guard(pass_id: str = "", step: str = "", path: object = "") -> None:
        seen.append((pass_id, step, str(path)))
        if step == phase:
            raise MemoryPressureError(available_mb=1, threshold_mb=512,
                                      pass_id=pass_id, phase=step, path=str(path))

    with patch.object(base, "_check_memory_pressure", _guard):
        with pytest.raises(MemoryPressureError) as caught:
            _Stub().analyze(tmp_path)
    assert (caught.value.pass_id, caught.value.phase) == ("stub", phase)
    assert caught.value.path == "a.stub"
    assert seen[-1] == ("stub", phase, "a.stub")


def test_a_run_with_headroom_is_untouched(tmp_path: Path) -> None:
    (tmp_path / "a.stub").write_text("x")
    with _headroom(10_000), patch.object(memory_headroom, "MIN_AVAILABLE_MB", 512):
        result = _Stub().analyze(tmp_path)
    assert isinstance(result, AnalysisResult) and not result.skipped


class TestTheReadIsRateLimited:
    """One ``time.monotonic()`` call while a reading of twice the threshold
    stands (0.1 s); near the threshold every check reads."""

    @staticmethod
    def _counting(mb: int) -> "tuple[list[int], object]":
        reads: list[int] = []

        def _reader() -> int:
            reads.append(1)
            return mb

        return reads, _reader

    def test_a_comfortable_reading_stands_for_the_interval(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reads, reader = self._counting(5000)
        clock = [100.0]
        monkeypatch.setattr(memory_headroom, "available_memory_mb", reader)
        monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 512)
        monkeypatch.setattr(memory_headroom.time, "monotonic", lambda: clock[0])
        for _ in range(50):
            memory_headroom.check_memory_pressure()
        assert len(reads) == 1
        clock[0] += 0.1
        memory_headroom.check_memory_pressure()
        assert len(reads) == 2

    def test_a_reading_near_the_threshold_does_not_stand(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reads, reader = self._counting(900)  # above 512, below 1024
        monkeypatch.setattr(memory_headroom, "available_memory_mb", reader)
        monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 512)
        for _ in range(3):
            memory_headroom.check_memory_pressure()
        assert len(reads) == 3

    def test_a_reading_stands_only_for_its_reader_and_threshold(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: 5000)
        monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 512)
        memory_headroom.check_memory_pressure()
        monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 10**9)
        with pytest.raises(MemoryPressureError):
            memory_headroom.check_memory_pressure()
        monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 512)
        memory_headroom.check_memory_pressure()
        monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: 10)
        with pytest.raises(MemoryPressureError):
            memory_headroom.check_memory_pressure()

    def test_an_unknown_headroom_does_not_stand(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: None)
        monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 512)
        memory_headroom.check_memory_pressure()
        assert memory_headroom._standing is None


def test_base_re_exports_the_guard_and_its_error() -> None:
    assert base.MemoryPressureError is memory_headroom.MemoryPressureError
    assert base._check_memory_pressure is memory_headroom.check_memory_pressure


class TestTheOtherPlacesTheGuardRuns:
    """Besides the analyzers' file loops: each linker, each run-status phase,
    and each slice."""

    @pytest.fixture(autouse=True)
    def _starved(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(memory_headroom, "available_memory_mb", lambda: 10)
        monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 512)

    def test_a_linker(self) -> None:
        from hypergumbo_core.linkers.registry import (
            LinkerContext, LinkerResult, _run_linker_with_cache,
        )

        ran: list[int] = []

        def _linker(ctx: LinkerContext) -> LinkerResult:  # pragma: no cover - never reached
            ran.append(1)
            return LinkerResult()

        ctx = LinkerContext(repo_root=Path("/test"))
        ctx.linker_pass_id = "some-linker"
        with pytest.raises(MemoryPressureError) as caught:
            _run_linker_with_cache(_linker, ctx)
        assert ran == [] and caught.value.pass_id == "some-linker"
        assert caught.value.phase == "linker"

    def test_a_phase(self) -> None:
        from hypergumbo_core import run_status

        with pytest.raises(MemoryPressureError) as caught:
            run_status.phase("Running linkers")
        assert caught.value.phase == "Running linkers"

    def test_a_slice(self) -> None:
        from hypergumbo_core.slice import SliceQuery, slice_graph

        with pytest.raises(MemoryPressureError, match=r"\(slice\)"):
            slice_graph([], [], SliceQuery(entrypoint="x"))

    def test_find_files_and_a_finder_of_its_own(self, tmp_path: Path) -> None:
        from hypergumbo_core.discovery import find_files, within_file_budget

        (tmp_path / "a.py").write_text("x")
        with pytest.raises(MemoryPressureError, match="finding files"):
            list(find_files(tmp_path, ["*.py"]))
        with pytest.raises(MemoryPressureError, match="finding files"):
            within_file_budget(tmp_path / "a.py")
