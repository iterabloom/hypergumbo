# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for run_status: the phase line, the heartbeat and the run summary.

Stacks are exercised with duck-typed fake frames rather than real ones,
because ``abridged_stack`` keeps only frames whose module is a hypergumbo
package, and this test module is not one. A fake frame carries exactly
the four attributes the walk reads (``f_globals``, ``f_code``, ``f_lineno``,
``f_back``), so each test states the stack it means.
"""

from __future__ import annotations

import io
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any, Optional

import pytest

from hypergumbo_core import run_status
from hypergumbo_core.run_status import (
    RunStatus, abridged_stack, format_duration,
)


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def _frame(module: str, qualname: str, line: int, back: Optional[Any] = None) -> Any:
    return SimpleNamespace(
        f_globals={"__name__": module},
        f_code=SimpleNamespace(co_qualname=qualname, co_name=qualname.rsplit(".", 1)[-1]),
        f_lineno=line,
        f_back=back,
    )


def _stack(*specs: tuple[str, str, int]) -> Any:
    """Build a frame chain from outermost to innermost; return the innermost."""
    frame = None
    for module, qualname, line in specs:
        frame = _frame(module, qualname, line, frame)
    return frame


def _wait_for(predicate: Any, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture(autouse=True)
def _no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HG_HEARTBEAT", raising=False)
    # The heartbeat's memory headroom, fixed so a line can be pinned whole.
    monkeypatch.setattr(run_status, "available_memory_mb", lambda: 3277)


@pytest.mark.parametrize("secs, text", [
    (0, "0s"), (59.9, "59s"), (60, "1m00s"), (192, "3m12s"),
    (3599, "59m59s"), (3720, "1h02m"),
])
def test_format_duration(secs: float, text: str) -> None:
    assert format_duration(secs) == text


def test_abridged_stack_keeps_hypergumbo_frames_outermost_first() -> None:
    frame = _stack(
        ("__main__", "main", 1),
        ("hypergumbo_core.cli", "run_survey", 100),
        ("concurrent.futures.thread", "_worker", 5),
        ("hypergumbo_core.linkers.registry", "run_all_linkers", 200),
        ("hypergumbo_lang_mainstream.py", "Analyzer.<locals>.visit", 300),
    )
    assert abridged_stack(frame, 4) == (
        "cli.run_survey > registry.run_all_linkers > py.Analyzer.visit:300"
    )


def test_abridged_stack_drops_wrappers_and_its_own_module() -> None:
    frame = _stack(
        ("hypergumbo_core.cli", "_releases_file_index.<locals>.wrapper", 1),
        ("hypergumbo_core.run_status", "reports_run.<locals>.wrapper", 2),
        ("hypergumbo_core.cli", "run_survey", 3),
    )
    assert abridged_stack(frame, 4) == "cli.run_survey:3"


def test_abridged_stack_collapses_recursion_and_truncates() -> None:
    frame = _stack(
        ("hypergumbo_core.a", "f1", 1),
        ("hypergumbo_core.a", "f2", 2),
        ("hypergumbo_core.a", "walk", 3),
        ("hypergumbo_core.a", "walk", 4),
        ("hypergumbo_core.a", "walk", 5),
        ("hypergumbo_core.a", "leaf", 6),
    )
    assert abridged_stack(frame, 2) == "… > a.walk (recursion x3) > a.leaf:6"
    assert abridged_stack(frame, 4) == "a.f1 > a.f2 > a.walk (recursion x3) > a.leaf:6"
    assert abridged_stack(frame, 1, elide=False) == "a.leaf:6"


def test_abridged_stack_innermost_recursion_keeps_line_number_first() -> None:
    frame = _stack(
        ("hypergumbo_lang_mainstream.py", "_format_annotation", 1170),
        ("hypergumbo_lang_mainstream.py", "_format_annotation", 1166),
    )
    assert abridged_stack(frame, 1, elide=False) == (
        "py._format_annotation:1166 (recursion x2)"
    )


def test_abridged_stack_without_qualname_falls_back_to_name() -> None:
    frame = SimpleNamespace(
        f_globals={"__name__": "hypergumbo_core.x"},
        f_code=SimpleNamespace(co_name="g"), f_lineno=9, f_back=None,
    )
    assert abridged_stack(frame, 4) == "x.g:9"


def test_abridged_stack_empty_for_idle_worker() -> None:
    frame = _stack(("threading", "run", 1), ("queue", "get", 2))
    assert abridged_stack(frame, 4) == ""


@pytest.mark.parametrize("raw, expected", [
    (None, (30.0, False)), ("5", (5.0, True)), ("0", (0.0, True)),
    ("-3", (0.0, True)), ("soon", (30.0, False)),
])
def test_heartbeat_interval(monkeypatch: pytest.MonkeyPatch, raw: Optional[str],
                            expected: tuple[float, bool]) -> None:
    if raw is not None:
        monkeypatch.setenv("HG_HEARTBEAT", raw)
    assert run_status._heartbeat_interval() == expected


def test_no_run_without_progress_or_without_a_tty() -> None:
    status = RunStatus(_Tty())
    assert status.begin(False) is False
    plain = RunStatus(io.StringIO())
    assert plain.begin(True) is False
    plain.phase("x")
    plain.item("y", 1, 2)
    plain.end(False)
    assert plain._stream_override.getvalue() == ""


def test_live_run_draws_phases_counts_and_one_complete_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HG_HEARTBEAT", "0")
    out = _Tty()
    status = RunStatus(out)
    token = status.begin(True)
    status.phase("Running linkers")
    status.phase("Running linkers")  # repeat: no new phase
    status.item("Computing centrality", 41, 53)
    inner = status.begin(False)  # nested: joins regardless of progress
    status.phase("Writing output")
    status.end(inner)
    assert "Complete" not in out.getvalue()
    status.end(token)
    text = out.getvalue()
    assert "\r[    0s] Running linkers (0s)" in text
    assert "· Computing centrality 41/53" in text
    assert text.count("Complete in 0s") == 1
    assert "Slowest phases" not in text  # a short run gets no summary
    assert "%" not in text and "ETA" not in text
    assert [label for label, _ in status._phases] == ["Running linkers", "Writing output"]


def test_slowest_phases_totals_repeated_labels() -> None:
    status = RunStatus(_Tty())
    status._phases = [("A", 0.0), ("B", 10.0), ("A", 100.0)]
    assert status.slowest_phases(400.0) == "A 5m10s, B 1m30s"


def test_summary_printed_for_a_long_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HG_HEARTBEAT", "0")
    out = _Tty()
    status = RunStatus(out)
    token = status.begin(True)
    status.phase("Running analyzers")
    status._start -= 120
    status._phases = [("Running analyzers", status._start)]
    status.end(token)
    assert "Complete in 2m00s" in out.getvalue()
    assert "Slowest phases: Running analyzers 2m00s" in out.getvalue()


def test_heartbeat_on_non_tty_when_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HG_HEARTBEAT", "0.01")
    out = io.StringIO()
    status = RunStatus(out)
    token = status.begin(True)
    assert token is True
    status.phase("Running analyzers")
    assert _wait_for(lambda: "Running analyzers" in out.getvalue())
    status.end(token)
    lines = out.getvalue().splitlines()
    assert "\r" not in out.getvalue()  # no redraws on a captured stream
    assert lines[0].startswith("[") and "Running analyzers" in lines[0]
    assert lines[-1] == "Complete in 0s"
    assert status._thread is None


def test_heartbeat_line_reports_owner_stack_and_one_line_per_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status = RunStatus(_Tty())
    status._start = time.monotonic()
    status._phases = [("Running analyzers", status._start)]
    status._owner_ident = 1
    me = threading.get_ident()
    analyzer = _stack(
        ("concurrent.futures.thread", "_worker", 1),
        ("hypergumbo_core.analyze.all_analyzers", "_run_costed", 2),
        ("hypergumbo_core.analyze.base", "TreeSitterAnalyzer._analyze_body", 4570),
    )
    frames = {
        1: _stack(("hypergumbo_core.analyze.all_analyzers", "run_all_analyzers", 442)),
        2: analyzer,
        3: _stack(("hypergumbo_core.linkers.cgo", "link", 7)),
        4: _stack(("hypergumbo_core.ranking", "score", 9)),  # unnamed thread
        5: _stack(("threading", "wait", 1)),  # idle worker: omitted
        me: _stack(("hypergumbo_core.x", "should_not_appear", 1)),
    }
    monkeypatch.setattr(sys, "_current_frames", lambda: frames)
    monkeypatch.setattr(run_status, "_WORKER_PASSES", {2: "javascript", 3: "cgo-linker"})
    lines = status.heartbeat_line(time.monotonic()).split("\n")
    assert lines == [
        "[    0s] Running analyzers (0s) · mem free 3.2 GB | main: all_analyzers.run_all_analyzers:442",
        "           cgo-linker  not counted  | cgo.link:7",
        "           javascript  not counted  | base.TreeSitterAnalyzer._analyze_body:4570",
        "           ranking     ranking.score:9",
    ]


def test_heartbeat_names_the_main_pass_and_caps_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status = RunStatus(_Tty())
    status._start = time.monotonic()
    status._owner_ident = 1
    frames = {1: _stack(("hypergumbo_core.linkers.websocket", "link", 3))}
    for ident in range(10, 20):
        frames[ident] = _stack(("hypergumbo_core.p", f"f{ident}", ident))
    monkeypatch.setattr(sys, "_current_frames", lambda: frames)
    monkeypatch.setattr(run_status, "_WORKER_PASSES", {1: "websocket-linker"})
    lines = status.heartbeat_line(time.monotonic()).split("\n")
    assert lines[0] == "[    0s] · mem free 3.2 GB | main (websocket-linker): websocket.link:3"
    assert len(lines) == 1 + 8 + 1
    assert lines[-1] == "           +2 more"


def test_heartbeat_shows_the_headroom_the_memory_guard_judges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One read per beat, of the number ``_check_memory_pressure`` compares
    with ``HYPERGUMBO_MIN_MEMORY_MB``; below 1 GB in MB, and nothing when it
    cannot be read (not Linux)."""
    status = RunStatus(_Tty())
    status._start = time.monotonic()
    status._owner_ident = 1
    monkeypatch.setattr(sys, "_current_frames", lambda: {})
    reads: list[int] = []

    def _reader() -> Optional[int]:
        reads.append(1)
        return 400

    monkeypatch.setattr(run_status, "available_memory_mb", _reader)
    assert status.heartbeat_line(time.monotonic()) == "[    0s] · mem free 400 MB"
    assert len(reads) == 1
    monkeypatch.setattr(run_status, "available_memory_mb", lambda: None)
    assert status.heartbeat_line(time.monotonic()) == "[    0s]"


def test_worker_pass_names_the_thread_and_restores_on_exit() -> None:
    ident = threading.get_ident()
    with run_status.worker_pass("outer"):
        assert run_status._WORKER_PASSES[ident] == "outer"
        with run_status.worker_pass("inner"):
            assert run_status._WORKER_PASSES[ident] == "inner"
        assert run_status._WORKER_PASSES[ident] == "outer"
    assert ident not in run_status._WORKER_PASSES


def test_heartbeat_line_when_owner_has_no_hypergumbo_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status = RunStatus(_Tty())
    status._start = time.monotonic()
    status._owner_ident = 1
    monkeypatch.setattr(sys, "_current_frames", lambda: {1: _stack(("threading", "x", 1))})
    assert status.heartbeat_line(time.monotonic()) == "[    0s] · mem free 3.2 GB"
    monkeypatch.setattr(sys, "_current_frames", lambda: {})
    assert status.heartbeat_line(time.monotonic()) == "[    0s] · mem free 3.2 GB"


def test_live_heartbeat_redraws_the_phase_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HG_HEARTBEAT", "0.01")
    out = _Tty()
    status = RunStatus(out)
    token = status.begin(True)
    status.phase("Running linkers with a long label")
    assert _wait_for(lambda: out.getvalue().count("\n") >= 1)
    status.end(token)
    beat = out.getvalue().split("\n")[0]
    # The beat overwrote the phase line in place, padded to its full width.
    assert beat.startswith("\r[    0s] Running linkers with a long label")


def test_live_multi_line_heartbeat_pads_only_its_first_line() -> None:
    out = _Tty()
    status = RunStatus(out)
    status._live = True
    status._stream = out
    status._drawn = 30
    status._write_line("short\n           worker  a.b:1")
    assert out.getvalue() == "\rshort" + " " * 25 + "\n           worker  a.b:1\n"


def test_other_stderr_writes_clear_the_phase_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HG_HEARTBEAT", "0")
    out = _Tty()
    monkeypatch.setattr(sys, "stderr", out)
    status = RunStatus()
    token = status.begin(True)
    assert sys.stderr is not out
    assert sys.stderr.isatty() is True  # delegated to the real stream
    status.phase("Running linkers")
    drawn = len(out.getvalue()) - 1
    print("UserWarning: something", file=sys.stderr)
    status.end(token)
    assert sys.stderr is out
    text = out.getvalue()
    assert "\r" + " " * drawn + "\rUserWarning: something\n" in text
    print("after", file=sys.stderr)
    assert out.getvalue().endswith("after\n")


def test_reports_run_ends_the_run_when_the_call_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HG_HEARTBEAT", "0")
    status = RunStatus(_Tty())
    monkeypatch.setattr(run_status, "STATUS", status)

    @run_status.reports_run
    def pipeline(repo: str, progress: bool = True) -> str:
        run_status.phase("Indexing files")
        run_status.item("files", 1, 1)
        if repo == "bad":
            raise RuntimeError("boom")
        return repo

    with pytest.raises(RuntimeError):
        pipeline("bad")
    assert status._depth == 0
    assert pipeline("ok", False) == "ok"
    assert pipeline("ok", progress=True) == "ok"
    assert status._depth == 0
    assert status._stream_override.getvalue().count("Complete in") == 2


def test_sketch_progress_reports_into_run_status(monkeypatch: pytest.MonkeyPatch) -> None:
    from hypergumbo_core.sketch import SketchProgress

    monkeypatch.setenv("HG_HEARTBEAT", "0")
    status = RunStatus(_Tty())
    monkeypatch.setattr(run_status, "STATUS", status)
    token = status.begin(True)
    prog = SketchProgress()
    prog.start_phase("config")
    prog.start_phase("analysis", cached=True)
    prog.start_phase("structure", cached=True)  # no cached text: plain name
    prog.update_item_progress("Computing centrality", 2, 5)
    prog.complete_phase("structure")
    prog.finish()
    prog.disable()
    prog.start_phase("format")
    prog.update_item_progress("ignored", 1, 1)
    status.end(token)
    assert [label for label, _ in status._phases] == [
        "Sketch: Extracting config",
        "Sketch: Loading cached analysis",
        "Sketch: Building structure",
    ]
    text = status._stream_override.getvalue()
    assert "· Computing centrality 2/5" in text
    assert "ignored" not in text


# -- counts: files done / total, bytes, rate, pass (item 9) --------------------


def _active(monkeypatch: pytest.MonkeyPatch, out: Optional[io.StringIO] = None) -> RunStatus:
    """A run started on a fresh process-wide status, heartbeat thread off."""
    monkeypatch.setenv("HG_HEARTBEAT", "0")
    status = RunStatus(out or io.StringIO())
    monkeypatch.setattr(run_status, "STATUS", status)
    assert status.begin(True) is True
    status.phase("Running analyzers")
    return status


def test_count_describes_stage_counts_bytes_and_rate_over_the_interval() -> None:
    count = run_status._Count("pass 2/2 edges", "files", 2210, 88 << 20, explicit=True)
    count.seen_at = 100.0
    count.done, count.bytes_done = 271, int(31.2 * (1 << 20))
    assert count.progress_text(110.0, advance=False) == (
        "pass 2/2 edges  271/2210 files  31.2 MB/88.0 MB  27.1 files/s"
    )
    assert count.seen_at == 100.0  # a report does not move the rate's reference
    count.progress_text(110.0, advance=True)
    count.done += 10
    assert count.progress_text(115.0, advance=True).endswith("2.0 files/s")
    assert count.progress_text(115.0, advance=False).endswith("0.0 files/s")  # no time elapsed


def test_count_says_what_it_does_not_know() -> None:
    no_total = run_status._Count("pass 1/2 symbols", "files", None, None, explicit=True)
    no_total.done, no_total.bytes_done = 3, 5000
    assert no_total.progress_text(no_total.seen_at, False) == (
        "pass 1/2 symbols  3 files (total not counted)  4 KB  0.0 files/s"
    )
    implicit = run_status._Count("parsed", "files", None, None, explicit=False)
    implicit.done = 7
    assert implicit.progress_text(implicit.seen_at, False) == (
        "parsed 7 files (total and later passes not counted)  0.0 files/s"
    )
    symbols = run_status._Count("fingerprints", "symbols", 9, None, explicit=True)
    symbols.ended = True
    assert symbols.progress_text(0.0, False) == "after fingerprints: not counted"


@pytest.mark.parametrize("n, text", [
    (0, "0 KB"), (5000, "4 KB"), (3 << 20, "3.0 MB"), (5 << 30, "5.00 GB"),
])
def test_format_bytes(n: int, text: str) -> None:
    assert run_status.format_bytes(n) == text


def test_counting_is_a_no_op_without_a_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    status = RunStatus(io.StringIO())
    monkeypatch.setattr(run_status, "STATUS", status)
    # A path that does not exist: no stat is taken when nothing will read it.
    run_status.stage_begin("pass 1/2 symbols", [tmp_path / "absent"])
    run_status.count_step(tmp_path / "absent", -1)
    run_status.count_parsed("a.js", 10)
    run_status.stage_end()
    assert status._counts == {}


def test_stage_counts_files_and_bytes_and_ends(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any,
) -> None:
    status = _active(monkeypatch)
    a, b = tmp_path / "a.cpp", tmp_path / "b.cpp"
    a.write_bytes(b"x" * 100)
    b.write_bytes(b"y" * 50)
    run_status.stage_begin("pass 1/2 symbols", [a, b, tmp_path / "gone.cpp"])
    count = status._counts[threading.get_ident()]
    assert (count.expected, count.bytes_total) == (3, 150)  # the unreadable file counts 0 bytes
    run_status.count_step(a, 100)
    run_status.count_step(b, -1)  # stat on request
    run_status.count_step(tmp_path / "gone.cpp", -1)
    assert (count.done, count.bytes_done, count.path) == (3, 150, tmp_path / "gone.cpp")
    run_status.stage_end()
    run_status.count_step(a, 100)  # past the stage: not counted
    assert count.done == 3 and count.ended
    run_status.stage_begin("fingerprints", total=4, unit="symbols")
    assert status._counts[threading.get_ident()].progress_text(0, False).startswith(
        "fingerprints  0/4 symbols")
    status.end(True)
    assert status._counts == {}


def test_count_parsed_counts_only_where_no_explicit_stage_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status = _active(monkeypatch)
    me = threading.get_ident()
    run_status.count_parsed("a.js", 10)
    run_status.count_parsed("b.js", 20)
    implicit = status._counts[me]
    assert (implicit.stage, implicit.explicit, implicit.done, implicit.bytes_done,
            implicit.path) == ("parsed", False, 2, 30, "b.js")
    run_status.stage_begin("pass 1/2 symbols", total=1)
    run_status.count_parsed("c.js", 5)  # the open explicit stage counts its own files
    assert status._counts[me].done == 0
    run_status.stage_end()
    run_status.count_parsed("d.js", 5)  # past it: a fresh implicit count
    assert (status._counts[me].stage, status._counts[me].done) == ("parsed", 1)


def test_worker_pass_end_and_phase_change_drop_the_thread_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status = _active(monkeypatch)
    me = threading.get_ident()
    with run_status.worker_pass("cpp"):
        run_status.stage_begin("pass 1/2 symbols", total=1)
        with run_status.worker_pass("inner"):
            pass
        assert me in status._counts  # an inner pass leaves the outer count
    assert me not in status._counts
    status._owner_ident = me
    status.phase("Stamping fingerprints")
    run_status.stage_begin("fingerprints", total=1, unit="symbols")
    status.phase("Stamping fingerprints")  # a repeat is not a new phase
    assert me in status._counts
    status.phase("Classifying symbols")
    assert me not in status._counts


def test_heartbeat_line_carries_counts_and_says_not_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status = RunStatus(_Tty())
    status._depth = 1
    status._start = time.monotonic()
    status._phases = [("Running analyzers", status._start)]
    status._owner_ident = 1
    frames = {
        1: _stack(("hypergumbo_core.cli", "run_survey", 5)),
        2: _stack(("hypergumbo_core.analyze.base", "iter_tree", 4924)),
        3: _stack(("hypergumbo_core.yaml_ansible", "find", 189)),
        4: _stack(("hypergumbo_core.ranking", "score", 9)),
    }
    monkeypatch.setattr(sys, "_current_frames", lambda: frames)
    monkeypatch.setattr(run_status, "_WORKER_PASSES", {2: "cpp", 3: "yaml_ansible"})
    cpp = run_status._Count("pass 1/2 symbols", "files", 526, 4 << 20, explicit=True)
    cpp.done, cpp.bytes_done = 5, 150 * 1024
    main = run_status._Count("fingerprints", "symbols", 9, None, explicit=True)
    status._counts = {2: cpp, 1: main}
    lines = status.heartbeat_line(cpp.seen_at).split("\n")
    assert lines[0].startswith("[    0s] Running analyzers (0s) · fingerprints  0/9 symbols")
    assert lines[0].endswith(" · mem free 3.2 GB | main: cli.run_survey:5")
    assert lines[1] == (
        "           cpp           pass 1/2 symbols  5/526 files  150 KB/4.0 MB"
        "  0.0 files/s  | base.iter_tree:4924"
    )
    assert lines[2] == "           ranking       ranking.score:9"  # no pass: no count claimed
    assert lines[3] == "           yaml_ansible  not counted  | yaml_ansible.find:189"


def test_current_files_report_names_each_counted_thread() -> None:
    status = RunStatus(io.StringIO())
    status._start = time.monotonic()
    status._owner_ident = 1
    started = run_status._Count("pass 2/2 edges", "files", 3, None, explicit=True)
    started.path = "/t/dom/bindings/Foo.cpp"
    fresh = run_status._Count("pass 1/2 symbols", "files", 3, None, explicit=True)
    ended = run_status._Count("pass 1 parse", "files", 3, None, explicit=True)
    ended.ended = True
    main = run_status._Count("fingerprints", "symbols", 3, None, explicit=True)
    main.path = "a.py"
    status._counts = {10: started, 11: fresh, 12: ended, 1: main}
    run_status._WORKER_PASSES.update({10: "cpp", 12: "python"})
    try:
        lines = status.current_files_report().split("\n")
    finally:
        run_status._WORKER_PASSES.pop(10)
        run_status._WORKER_PASSES.pop(12)
    assert lines[0].startswith("Current files (SIGUSR1) [")
    assert sorted(lines[1:]) == sorted([
        "           cpp  pass 2/2 edges  /t/dom/bindings/Foo.cpp",
        "           thread 11  pass 1/2 symbols  (no item started yet)",
        "           python  pass 1 parse  (between counted stages)",
        "           main  fingerprints  a.py",
    ])
    status._counts = {}
    assert status.current_files_report().split("\n")[1] == (
        "           no thread is in a counted stage")


_SIGUSR1 = getattr(__import__("signal"), "SIGUSR1", None)


@pytest.mark.skipif(_SIGUSR1 is None, reason="the platform has no SIGUSR1")
def test_sigusr1_prints_current_files_while_a_run_counts_and_survives_outside_it(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str],
) -> None:
    import os
    import signal

    seen: list[int] = []
    previous = signal.signal(signal.SIGUSR1, lambda signum, frame: seen.append(signum))
    try:
        token = run_status.install_sigusr1()
        assert token[0] and signal.getsignal(signal.SIGUSR1) is run_status._on_sigusr1
        monkeypatch.setenv("HG_HEARTBEAT", "0")
        status = RunStatus(io.StringIO())
        monkeypatch.setattr(run_status, "STATUS", status)
        # No run (progress off): the process lives and says how to get counts.
        os.kill(os.getpid(), signal.SIGUSR1)
        err = capfd.readouterr().err
        assert "no file counts are kept now" in err and "HG_HEARTBEAT" in err
        status.begin(True)
        status.phase("Running analyzers")
        run_status.stage_begin("pass 2/2 edges", total=2)
        run_status.count_step("dom/cache/Cache.cpp", 10)
        os.kill(os.getpid(), signal.SIGUSR1)
        err = capfd.readouterr().err  # descriptor 2, not the status stream
        assert "Current files (SIGUSR1)" in err and "dom/cache/Cache.cpp" in err
        status.end(True)
        os.kill(os.getpid(), signal.SIGUSR1)  # after the run: still ours, still alive
        assert "no file counts are kept now" in capfd.readouterr().err
        assert seen == []
        run_status.restore_sigusr1(token)
        os.kill(os.getpid(), signal.SIGUSR1)  # the caller's handler is back
        assert _wait_for(lambda: seen == [signal.SIGUSR1])
    finally:
        signal.signal(signal.SIGUSR1, previous)


def test_idle_report_names_the_threads_with_hypergumbo_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    main = threading.main_thread().ident
    frames = {
        2: _stack(("hypergumbo_core.sketch", "embed", 5), ("hypergumbo_core.sketch", "encode", 6)),
        main: _stack(("hypergumbo_core.cli", "_main", 3), ("hypergumbo_core.cache", "evict", 9)),
        3: _stack(("threading", "wait", 1)),
    }
    monkeypatch.setattr(sys, "_current_frames", lambda: frames)
    lines = RunStatus(io.StringIO()).idle_report().split("\n")
    assert lines[0].startswith("hypergumbo (SIGUSR1): no file counts are kept now.")
    assert lines[1:] == [
        "           main  cli._main > cache.evict:9",
        "           sketch  sketch.encode:6",
    ]


@pytest.mark.skipif(_SIGUSR1 is None, reason="the platform has no SIGUSR1")
def test_cli_main_keeps_sigusr1_from_killing_the_command_and_restores_the_caller(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str],
) -> None:
    import os
    import signal

    from hypergumbo_core import cli

    def command(argv: Any) -> int:
        os.kill(os.getpid(), signal.SIGUSR1)  # the default action would end the process
        return 0

    seen: list[int] = []
    previous = signal.signal(signal.SIGUSR1, lambda signum, frame: seen.append(signum))
    try:
        monkeypatch.setattr(cli, "_main", command)
        assert cli.main([]) == 0
        assert "no file counts are kept now" in capfd.readouterr().err
        assert seen == []  # the caller's handler was not the one answering
        os.kill(os.getpid(), signal.SIGUSR1)
        assert _wait_for(lambda: seen == [signal.SIGUSR1])  # and it is back
    finally:
        signal.signal(signal.SIGUSR1, previous)


def test_sigusr1_not_taken_off_the_main_thread_without_the_signal_or_by_a_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import signal

    taken: list[Any] = []
    monkeypatch.setattr(signal, "signal", lambda *a: taken.append(a))
    status = _active(monkeypatch)  # library use: a status run takes no signal
    status.end(True)
    assert taken == []

    off_main: list[Any] = []
    worker = threading.Thread(target=lambda: off_main.append(run_status.install_sigusr1()))
    worker.start()
    worker.join()
    assert off_main == [(False, None)] and taken == []
    run_status.restore_sigusr1(off_main[0])
    assert taken == []

    # A handler installed from C reads as None: the default goes back.
    monkeypatch.setattr(signal, "signal", lambda *a: taken.append(a) or None)
    token = run_status.install_sigusr1()
    run_status.restore_sigusr1(token)
    assert taken[-1] == (signal.SIGUSR1, signal.SIG_DFL)

    taken.clear()
    monkeypatch.delattr(signal, "SIGUSR1", raising=False)
    assert run_status.install_sigusr1() == (False, None) and taken == []


def test_a_run_that_ends_before_its_first_phase_keeps_its_own_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``end()`` after no phase printed nothing but a ValueError from the summary,
    raised from ``reports_run``'s ``finally`` over the pipeline's real exception."""
    monkeypatch.setenv("HG_HEARTBEAT", "0")
    status = RunStatus(io.StringIO())
    monkeypatch.setattr(run_status, "STATUS", status)

    @run_status.reports_run
    def pipeline(progress: bool = True) -> None:
        raise KeyError("the real failure")

    with pytest.raises(KeyError, match="the real failure"):
        pipeline()
    assert status.slowest_phases(time.monotonic()) == ""
    assert status._stream_override.getvalue().splitlines() == ["Complete in 0s"]


class _SignallingRaw(io.RawIOBase):
    """A raw stream whose write sends SIGUSR1 to this process: the handler then
    runs inside the buffered writer above it, which holds its own lock."""

    def __init__(self) -> None:
        self.data = b""

    def writable(self) -> bool:
        return True

    def write(self, b: Any) -> int:
        import os
        import signal

        os.kill(os.getpid(), signal.SIGUSR1)
        self.data += bytes(b)
        return len(b)


@pytest.mark.skipif(_SIGUSR1 is None, reason="the platform has no SIGUSR1")
def test_sigusr1_inside_a_stderr_write_raises_nothing_into_it(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str],
) -> None:
    """A second write to a buffered stream from inside its own write raises
    "reentrant call"; the handler must not write to sys.stderr at all."""
    import signal

    previous = signal.getsignal(signal.SIGUSR1)
    try:
        raw = _SignallingRaw()
        stream = io.TextIOWrapper(io.BufferedWriter(raw), write_through=True)
        monkeypatch.setattr(sys, "stderr", stream)
        run_status.install_sigusr1()
        status = _active(monkeypatch)
        run_status.stage_begin("pass 1/2 symbols", total=1)
        run_status.count_step("ipc/glue/MessageChannel.cpp", 5)
        print("a warning while the run counts", file=sys.stderr)  # the signal lands in here
        stream.flush()
        assert raw.data == b"a warning while the run counts\n"
        assert "ipc/glue/MessageChannel.cpp" in capfd.readouterr().err
        status.end(True)
    finally:
        signal.signal(signal.SIGUSR1, previous)


@pytest.mark.skipif(_SIGUSR1 is None, reason="the platform has no SIGUSR1")
def test_sigusr1_does_not_wait_on_the_lock_the_heartbeat_holds(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str],
) -> None:
    import os
    import signal

    previous = signal.getsignal(signal.SIGUSR1)
    try:
        run_status.install_sigusr1()
        status = _active(monkeypatch)
        run_status.stage_begin("pass 2/2 edges", total=1)
        run_status.count_step("xpcom/base/nsCOMPtr.cpp", 5)
        held, release = threading.Event(), threading.Event()
        timed_out: list[bool] = []

        def heartbeat_like() -> None:
            with status._lock:
                held.set()
                timed_out.append(not release.wait(3))

        holder = threading.Thread(target=heartbeat_like)
        holder.start()
        assert held.wait(3)
        os.kill(os.getpid(), signal.SIGUSR1)  # the handler runs before the next line
        release.set()
        holder.join()
        assert timed_out == [False]  # the handler did not wait for the lock
        assert "xpcom/base/nsCOMPtr.cpp" in capfd.readouterr().err
        # The main thread holding the lock itself: no deadlock either.
        with status._lock:
            os.kill(os.getpid(), signal.SIGUSR1)
        assert "xpcom/base/nsCOMPtr.cpp" in capfd.readouterr().err
        status.end(True)
    finally:
        signal.signal(signal.SIGUSR1, previous)


def test_sigusr1_handler_swallows_a_failed_write(monkeypatch: pytest.MonkeyPatch) -> None:
    def closed(fd: int, data: bytes) -> int:
        raise OSError(9, "Bad file descriptor")

    monkeypatch.setattr(run_status.os, "write", closed)
    status = RunStatus(io.StringIO())
    status._drawn = 10  # a phase line is drawn: the report starts on a new line
    status._on_signal(10, None)  # raises nothing


def test_a_forked_child_gets_a_new_lock_and_no_live_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """What ``os.register_at_fork`` runs in a child: the heartbeat thread
    that may hold the parent's lock is not there to release it, and the
    live line is the parent's to draw."""
    held = run_status.STATUS._lock
    monkeypatch.setattr(run_status.STATUS, "_lock", held)
    monkeypatch.setattr(run_status.STATUS, "_live", True)
    run_status._status_after_fork()
    assert run_status.STATUS._lock is not held
    assert run_status.STATUS._live is False
