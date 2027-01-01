# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fail-open containment at the analyzer + linker orchestrators (§17).

§17 of the spec guarantees that ``hypergumbo run`` emits valid (if partial)
JSON even when analysis is incomplete: a single failing pass must not abort
the whole run. The subjects here are the two orchestrators, where an
exception escaping a whole pass surfaces from ``future.result()`` or the
direct call and, uncontained, would kill the entire run (history: WI-madal
L3):

* ``analyze/all_analyzers.run_all_analyzers`` — the threaded analyzer
  dispatcher (the production path used by ``cli.run_survey``), and
* ``linkers/registry.run_all_linkers`` — the linker dispatcher, in BOTH its
  serial (single-linker priority group) and parallel (multi-linker group)
  branches.

A crashed pass is recorded *pass-level* (it is not tied to one file) via
``Limits.record_crashed_pass`` -> ``skipped_passes`` with a ``crashed:``
reason, distinct from the deliberate "no files matched" / "grammar not
available" skips, and ``partial_results_reason`` is set so the top-level
honesty signal fires. The crash travels on these existing channels; there is
no crash-specific output field.

Two exceptions are not contained and reach the CLI: a ``CatalogueError``
raised by an analyzer, and memory exhaustion in any pass
(``TestMemoryExhaustionIsNotContained``).
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from hypergumbo_core import pool_threads as _pool_threads
from hypergumbo_core.analyze import all_analyzers as _all_analyzers
from hypergumbo_core.analyze import registry as _analyzer_registry_mod
from hypergumbo_core.analyze.base import AnalysisResult, MemoryPressureError
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.ir import AnalysisRun
from hypergumbo_core.limits import Limits
from hypergumbo_core.linkers import registry as _linker_registry_mod
from hypergumbo_core.linkers.registry import (
    LinkerContext,
    LinkerResult,
    register_linker,
    run_all_linkers,
)


@pytest.fixture(autouse=True)
def _isolate_registries():
    """Isolate both the analyzer and linker registries for each test.

    Saves and clears each registry (and the analyzer discovery flag) so a test
    sees only the fakes it registers, then restores the originals afterward —
    other test files on the same xdist worker rely on the import-time
    registrations.
    """
    saved_analyzers = dict(_analyzer_registry_mod._ANALYZER_REGISTRY)
    saved_discovered = _analyzer_registry_mod._discovered
    saved_linkers = dict(_linker_registry_mod._LINKER_REGISTRY)
    _analyzer_registry_mod._ANALYZER_REGISTRY.clear()
    _analyzer_registry_mod._discovered = False
    _linker_registry_mod._LINKER_REGISTRY.clear()
    yield
    _analyzer_registry_mod._ANALYZER_REGISTRY.clear()
    _analyzer_registry_mod._ANALYZER_REGISTRY.update(saved_analyzers)
    _analyzer_registry_mod._discovered = saved_discovered
    _linker_registry_mod._LINKER_REGISTRY.clear()
    _linker_registry_mod._LINKER_REGISTRY.update(saved_linkers)


def _healthy_analysis_result(pass_id: str) -> AnalysisResult:
    """A minimal non-skipped analyzer result that survives full collection."""
    run = MagicMock(spec=AnalysisRun)
    run.to_dict.return_value = {"pass": pass_id}
    run.pass_id = pass_id
    run.failed_files = []
    return AnalysisResult(
        run=run, symbols=[], edges=[], usage_contexts=[], skipped=False
    )


class TestLimitsRecordCrashedPass:
    """Limits.record_crashed_pass — the shared pass-level crash channel."""

    def test_records_pass_and_reason(self) -> None:
        """A crash lands in skipped_passes with a 'crashed:' reason + sets partial flag."""
        limits = Limits()
        limits.record_crashed_pass("python", RuntimeError("boom"))
        # WI-dukoh: the prose keeps the exception text (payload a code cannot
        # express) and the code carries the classification.
        assert limits.skipped_passes == [
            {"pass": "python", "reason": "crashed: RuntimeError: boom",
             "silence_reason": "pass_crashed"}
        ]
        assert limits.partial_results_reason  # top-level honesty signal fires
        # And it surfaces in the serialized limits block consumers read.
        assert {"pass": "python", "reason": "crashed: RuntimeError: boom",
                "silence_reason": "pass_crashed"} in (
            limits.to_dict()["skipped_passes"]
        )

    def test_does_not_clobber_existing_partial_reason(self) -> None:
        """An already-set partial_results_reason is preserved, not overwritten."""
        limits = Limits()
        limits.partial_results_reason = "preset reason"
        limits.record_crashed_pass("go", ValueError("nope"))
        assert limits.partial_results_reason == "preset reason"
        assert limits.skipped_passes[0]["pass"] == "go"


class TestAnalyzerOrchestratorFailOpen:
    """analyze/all_analyzers.run_all_analyzers — threaded production dispatcher."""

    def test_crashing_analyzer_does_not_abort_run(self, tmp_path: Path) -> None:
        """A crashing analyzer is contained; sibling results + partial output survive."""

        @register_analyzer("healthy-an", priority=10, language_state="no_language")
        def _healthy(root, **kwargs):
            return _healthy_analysis_result("healthy-an")

        @register_analyzer("crash-an", priority=20, language_state="no_language")
        def _crash(root, **kwargs):
            raise RuntimeError("analyzer boom")

        # Pin discovery so ensure_discovered() does not repopulate real analyzers.
        _analyzer_registry_mod._discovered = True

        (analysis_runs, _syms, _edges, _ucs, limits, _cap, _man) = (
            _all_analyzers.run_all_analyzers(tmp_path)
        )

        # The healthy analyzer's run survived the sibling crash (loop continued).
        assert any(r.get("pass") == "healthy-an" for r in analysis_runs)
        # The crash was contained and recorded pass-level.
        crashed = [s for s in limits.skipped_passes if s["pass"] == "crash-an"]
        assert len(crashed) == 1
        assert crashed[0]["reason"].startswith("crashed: RuntimeError")
        assert "analyzer boom" in crashed[0]["reason"]
        assert limits.partial_results_reason

    def test_a_broken_catalogue_file_is_not_contained(self, tmp_path: Path) -> None:
        """The exception to fail-open: a CatalogueError (a user's
        library_signatures.d file that does not parse) would crash the pass
        identically on every run, and containing it would emit a map with the
        language missing at exit 0. It reaches the CLI, which exits 2."""
        from hypergumbo_core.yaml_catalogs import CatalogueError

        @register_analyzer("catalogue-an", priority=10,
                           language_state="no_language")
        def _broken(root, **kwargs):
            raise CatalogueError("library signature file /x/go.yaml: bad")

        _analyzer_registry_mod._discovered = True
        with pytest.raises(CatalogueError, match=r"/x/go\.yaml"):
            _all_analyzers.run_all_analyzers(tmp_path)


class TestLinkerOrchestratorFailOpen:
    """linkers/registry.run_all_linkers — serial + parallel dispatch paths."""

    @staticmethod
    def _ctx() -> LinkerContext:
        return LinkerContext(repo_root=Path("/test"))

    def test_serial_crashing_linker_does_not_abort(self) -> None:
        """Distinct priorities -> serial path; a crash is contained without a limits sink."""

        @register_linker("healthy-ser", priority=10)
        def _healthy(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        @register_linker("crash-ser", priority=20)
        def _crash(ctx: LinkerContext) -> LinkerResult:
            raise RuntimeError("linker serial boom")

        # No limits passed: containment must still hold (limits-is-None branch).
        results = run_all_linkers(self._ctx())
        names = {name for name, _ in results}
        assert "healthy-ser" in names
        assert "crash-ser" not in names

    def test_parallel_crashing_linker_does_not_abort(self) -> None:
        """Same priority -> parallel ThreadPoolExecutor path; a crash is contained."""

        @register_linker("healthy-par", priority=30)
        def _healthy(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        @register_linker("crash-par", priority=30)
        def _crash(ctx: LinkerContext) -> LinkerResult:
            raise RuntimeError("linker parallel boom")

        results = run_all_linkers(self._ctx())
        names = {name for name, _ in results}
        assert "healthy-par" in names
        assert "crash-par" not in names

    def test_crash_recorded_into_limits_when_supplied(self) -> None:
        """When a Limits sink is supplied, the crashed linker is recorded pass-level."""

        @register_linker("crash-rec", priority=15)
        def _crash(ctx: LinkerContext) -> LinkerResult:
            raise ValueError("recorded boom")

        limits = Limits()
        run_all_linkers(self._ctx(), limits=limits)
        crashed = [s for s in limits.skipped_passes if s["pass"] == "crash-rec"]
        assert len(crashed) == 1
        assert crashed[0]["reason"].startswith("crashed: ValueError")
        assert "recorded boom" in crashed[0]["reason"]

    def test_enclosure_post_pass_crash_is_contained(self, monkeypatch) -> None:
        """The enclosure post-pass is itself a pass; a crash there must not abort.

        ``_connect_synthetic_to_enclosing`` runs after the priority-group loop
        and mints its own AnalysisRun, so it is a §17 pass. A crash in it is
        contained: the priority-group linker results gathered so far survive,
        and the crash is recorded as the 'enclosure' pass.
        """

        @register_linker("healthy-enc", priority=40)
        def _healthy(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        def _boom(*args, **kwargs):
            raise RuntimeError("enclosure boom")

        monkeypatch.setattr(
            _linker_registry_mod, "_connect_synthetic_to_enclosing", _boom
        )

        limits = Limits()
        results = run_all_linkers(self._ctx(), limits=limits)
        names = {name for name, _ in results}
        assert "healthy-enc" in names  # priority-group linker survived
        assert "enclosure" not in names  # crashed post-pass not appended
        crashed = [s for s in limits.skipped_passes if s["pass"] == "enclosure"]
        assert len(crashed) == 1
        assert crashed[0]["reason"].startswith("crashed: RuntimeError")
        assert "enclosure boom" in crashed[0]["reason"]


class TestMemoryExhaustionIsNotContained:
    """The other exception to fail-open: memory. A ``MemoryPressureError``
    (the guard between files found less headroom than
    ``HYPERGUMBO_MIN_MEMORY_MB``) or a ``MemoryError`` is a condition of the
    machine, which every later pass meets too. Contained as one crashed pass,
    the run would go on and write a partial map at exit 0 that reads as a
    repository with no calls. It reaches the CLI, which stops the run."""

    @staticmethod
    def _ctx() -> LinkerContext:
        return LinkerContext(repo_root=Path("/test"))

    @pytest.mark.parametrize("exc", [
        MemoryPressureError("Available memory (10 MB) below 512 MB"),
        MemoryError(),
    ])
    def test_an_analyzer_out_of_memory_stops_the_run(
        self, tmp_path: Path, exc: BaseException,
    ) -> None:
        @register_analyzer("oom-an", priority=10, language_state="no_language")
        def _oom(root, **kwargs):
            raise exc

        @register_analyzer("after-an", priority=20, language_state="no_language")
        def _after(root, **kwargs):
            return _healthy_analysis_result("after-an")

        _analyzer_registry_mod._discovered = True
        with pytest.raises(type(exc)):
            _all_analyzers.run_all_analyzers(tmp_path)

    def test_a_queued_analyzer_does_not_start_after_the_stop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With one worker the second analyzer is still queued when the first
        runs out of memory: it is cancelled, not run into the same shortage."""
        started: list[str] = []

        @register_analyzer("oom-first", priority=10, language_state="no_language")
        def _oom(root, **kwargs):
            started.append("oom-first")
            raise MemoryPressureError("low")

        @register_analyzer("queued", priority=20, language_state="no_language")
        def _queued(root, **kwargs):
            started.append("queued")
            return _healthy_analysis_result("queued")

        _analyzer_registry_mod._discovered = True
        monkeypatch.setattr(_pool_threads.os, "cpu_count", lambda: 1)
        with pytest.raises(MemoryPressureError):
            _all_analyzers.run_all_analyzers(tmp_path)
        assert started == ["oom-first"]

    def test_the_stop_does_not_wait_for_the_main_thread(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The worker that runs out of memory stops the queue itself. The main
        thread learns of it only when it collects that result, and a free worker
        does not wait for that, so a stop made from the main thread alone can
        come after the worker has taken the next analyzer. The test holds the
        main thread back to open that window every time."""
        import concurrent.futures
        import time

        started: list[str] = []
        result = concurrent.futures.Future.result

        def _late(future, timeout=None):
            try:
                return result(future, timeout)
            except MemoryError:
                time.sleep(0.2)
                raise

        @register_analyzer("oom-first", priority=10, language_state="no_language")
        def _oom(root, **kwargs):
            started.append("oom-first")
            raise MemoryPressureError("low")

        @register_analyzer("queued", priority=20, language_state="no_language")
        def _queued(root, **kwargs):
            started.append("queued")
            return _healthy_analysis_result("queued")

        _analyzer_registry_mod._discovered = True
        monkeypatch.setattr(_pool_threads.os, "cpu_count", lambda: 1)
        monkeypatch.setattr(concurrent.futures.Future, "result", _late)
        with pytest.raises(MemoryPressureError):
            _all_analyzers.run_all_analyzers(tmp_path)
        assert started == ["oom-first"]

    @pytest.mark.parametrize("priorities", [(10, 20), (30, 30)], ids=["serial", "parallel"])
    def test_a_linker_out_of_memory_stops_the_run(self, priorities) -> None:
        @register_linker("oom-ln", priority=priorities[0])
        def _oom(ctx: LinkerContext) -> LinkerResult:
            raise MemoryPressureError("low")

        @register_linker("other-ln", priority=priorities[1])
        def _other(ctx: LinkerContext) -> LinkerResult:
            return LinkerResult()

        limits = Limits()
        with pytest.raises(MemoryPressureError):
            run_all_linkers(self._ctx(), limits=limits)
        assert not [s for s in limits.skipped_passes if s["pass"] == "oom-ln"]

    def test_the_enclosure_pass_out_of_memory_stops_the_run(self, monkeypatch) -> None:
        def _oom(*args, **kwargs):
            raise MemoryError()

        monkeypatch.setattr(
            _linker_registry_mod, "_connect_synthetic_to_enclosing", _oom
        )
        limits = Limits()
        with pytest.raises(MemoryError):
            run_all_linkers(self._ctx(), limits=limits)
        assert limits.skipped_passes == []
