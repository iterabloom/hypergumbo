# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run status for humans watching a long run: a phase line, a heartbeat, a summary.

What it replaces
----------------
``run_survey`` and the sketch each kept their own progress reporter, and both
printed ``[ 55%] Running linkers... ETA 349s``. The percentage was a constant
written next to each phase marker, and the ETA was ``elapsed / pct``, so it
was only as good as a guess made when the phase table was written. On a
cold self-run with two cores the survey spent most of its time under one
label while the ETA counted down past zero. The two reporters also each printed
their own ``Complete in``: ``hypergumbo <path>`` runs the survey nested inside
the sketch, so a run ended with two completion lines (856.6s, then 1702.1s)
and nothing at all printed for the 845 s between them.

What it does
------------
One process-global ``RunStatus`` that both pipelines report into:

* **Phase line.** ``phase("Running linkers")`` redraws one ``\\r`` line with the
  run's elapsed time and the phase's own elapsed time. It does not show a
  percentage or an ETA: neither had a basis.
  ``item(label, current, total)`` appends a real count when a phase has
  one (files embedded, files analyzed).
* **Heartbeat.** Every ``HG_HEARTBEAT`` seconds (default 30) a daemon thread
  prints permanent lines. The first holds the phase, its elapsed time, and
  an abridged stack of the thread that started the run: its innermost
  hypergumbo frames, outermost first (``main: survey.run_survey >
  registry.run_all_linkers > cgo.link_cgo:212``). Then one line per busy
  pool worker: the pass it is running and its innermost frame
  (``bash  bash.find_bash_files:235``). The worker lines matter because
  analyzers and linkers run in ``ThreadPoolExecutor``s, and while they run
  the main thread only waits on futures. They were first one comma-joined
  tally on the main line, and six workers made it unreadable: ``, `` between
  workers and `` > `` inside each, a leading ``…`` on every one, and no pass
  name, so generic base-class code (``base.TreeSitterAnalyzer._analyze_body``)
  could not say which language it was analyzing. The pass name comes from
  ``worker_pass``, which the analyzer and linker pools enter around each
  pass; a thread outside both is named by the module of its outermost
  hypergumbo frame. The lines are permanent so the scrollback is a timeline
  of where the run spent its time, which a ``\\r`` line that keeps
  overwriting itself cannot give.
* **Memory headroom.** The first line also says how much more memory the
  process may take (``mem free 3.2 GB``, ``memory_headroom``): the same
  number the guard between an analyzer's files compares with
  ``HYPERGUMBO_MIN_MEMORY_MB`` before it stops the run, read once per beat,
  so the margin is in the timeline before a run stops on it.
* **Counts.** A pass that knows how much it has to do opens a counted stage
  (``stage_begin``) and counts each item it finishes (``count_step``).
  The heartbeat then gives that thread's line the stage, ``done/total``
  items, bytes done of bytes total, and the items per second since the
  previous beat: ``cpp  pass 2/2 edges  812/2210 files  31.2 MB/88.0 MB
  27.1 files/s``. A pass that goes over its files several times opens one
  stage per pass, so a count never reaches 100% and then keeps going. A
  thread running a named pass with no stage open says ``not counted``, and
  once a stage ends it says ``after <stage>: not counted``: no number is
  shown that nobody counted. An analyzer that never opens a stage but parses
  through ``record_partial_parse`` (js_ts, c, objc, go and the other
  analyzers with their own loop) is counted there, as an implicit ``parsed``
  count whose total and later passes are unknown and are said to be. The serial stages after
  the analyzers count on the main line: finished linkers out of all active
  ones (``item``), symbols fingerprinted out of all symbols.
  Counting costs one dict lookup per item when no run is active, and two
  integer additions when one is.
* **Current files on request.** ``SIGUSR1`` (``kill -USR1 <pid>``) prints
  the file each counted thread is on while a run counts, and otherwise says
  why nothing is counted and where each thread is. ``cli.main`` takes the
  signal for the whole command (``install_sigusr1``), on the main thread of
  a process that has it, and puts the previous handler back on return: the
  default action of ``SIGUSR1`` is to terminate, and a command spends time
  outside any status run. Library use never installs it. The
  handler writes to file descriptor 2 with ``os.write`` and takes no lock,
  so it cannot raise into a write it interrupts or wait on the heartbeat.
* **Summary.** When the outermost run ends: ``Complete in 28m22s``, and for
  a run of 30 s or more the slowest phases, so "what was slow" is answered
  without re-running under a profiler.
* **Clean interleaving.** On a live run ``sys.stderr`` is wrapped so that any
  other write (a ``UserWarning``, a ``print(..., file=sys.stderr)``) first
  clears the phase line. Before, a warning landed mid-line:
  ``[ 55%] Running linkers... ETA 349s    /usr/.../cli.py:12846: UserWarning``.

Why sample stacks instead of instrumenting
------------------------------------------
The pipeline has well over a hundred passes and dozens of non-pass phases.
Naming every one of them by hand would rot, and per-call hooks such as
``sys.setprofile`` cost time in the hot analyzer loops. ``sys._current_frames()``
returns every thread's current frame in one call. Walking a few dozen
``f_back`` links once per interval costs microseconds every 30 seconds and
adds nothing to the code being observed. A sample shows where the run is at
that instant, not how long each part took, but at a 30 s interval the
timeline is fine-grained enough to locate a part that takes minutes.

When it is active
-----------------
A run is *live* when the caller asked for progress and the stream is a TTY:
captured stderr never gets ``\\r`` redraws (WI-vuhas). The heartbeat runs on
a live run, and also on a non-TTY run when ``HG_HEARTBEAT`` is set
explicitly, for logs and agent harnesses that want the timeline without the
redraws. ``HG_HEARTBEAT=0`` disables the heartbeat.

Nesting
-------
``begin``/``end`` keep a depth count, so the survey nested inside a sketch
joins the sketch's run instead of starting its own clock: one timeline and
one ``Complete`` line. ``reports_run`` decorates a pipeline entry point and
calls ``end`` in a ``finally``, so a run that raises leaves no depth behind
for the next run in the same process.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import os
import signal
import sys
import threading
import time
from typing import IO, Any, Callable, Iterator, Optional, Sequence, TypeVar

from .memory_headroom import available_memory_mb, check_memory_pressure, format_headroom

_F = TypeVar("_F", bound=Callable[..., Any])

DEFAULT_HEARTBEAT_SECONDS = 30.0
_ENV_HEARTBEAT = "HG_HEARTBEAT"
_MAIN_FRAMES = 4
_MAX_WORKER_LINES = 8
_WORKER_INDENT = " " * 11
_SUMMARY_PHASES = 3
_SUMMARY_MIN_SECONDS = DEFAULT_HEARTBEAT_SECONDS


def format_duration(seconds: float) -> str:
    """``42s`` / ``3m12s`` / ``1h02m``: short enough for a status line."""
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{(s % 3600) // 60:02d}m"


def _frame_label(frame: Any) -> Optional[str]:
    """``module_tail.qualname`` for a hypergumbo frame, None for any other.

    Frames are kept by their module's ``__name__``, so stdlib, threading,
    concurrent.futures and third-party frames drop out. Decorator
    ``wrapper`` frames drop out too: they say nothing about where the run
    is. What is left is the part of the stack a hypergumbo reader can act on.
    """
    module = frame.f_globals.get("__name__", "")
    if not module.startswith("hypergumbo") or module == __name__:
        return None
    code = frame.f_code
    qualname = getattr(code, "co_qualname", code.co_name)
    if qualname.endswith(".wrapper"):
        return None
    return f"{module.rsplit('.', 1)[-1]}.{qualname.replace('<locals>.', '')}"


def _collapsed_frames(frame: Any) -> tuple[list[list[Any]], int]:
    """A thread's hypergumbo frames as ``[label, depth]``, outermost first.

    Consecutive frames with one label (recursion) collapse into one entry
    whose depth counts them. Also returns the innermost frame's line number.
    """
    labels: list[str] = []
    innermost_line = 0
    while frame is not None:
        label = _frame_label(frame)
        if label is not None:
            if not labels:
                innermost_line = frame.f_lineno
            labels.append(label)
        frame = frame.f_back
    collapsed: list[list[Any]] = []
    for label in reversed(labels):
        if collapsed and collapsed[-1][0] == label:
            collapsed[-1][1] += 1
        else:
            collapsed.append([label, 1])
    return collapsed, innermost_line


def abridged_stack(frame: Any, max_frames: int, elide: bool = True) -> str:
    """The innermost ``max_frames`` hypergumbo frames, outermost first.

    The innermost frame carries its line number, which is what places a
    sample inside a function hundreds of lines long (``run_survey``).
    Recursion shows after it as ``(recursion xN)``; a bare ``xN`` ran into
    the line number (``x2:1166``). A cut-off stack starts with ``…`` unless
    ``elide`` is False. An empty string means the thread had no hypergumbo
    frame, which is an idle pool worker.
    """
    collapsed, innermost_line = _collapsed_frames(frame)
    if not collapsed:
        return ""
    parts = []
    for i, (label, depth) in enumerate(collapsed):
        text = f"{label}:{innermost_line}" if i == len(collapsed) - 1 else label
        parts.append(f"{text} (recursion x{depth})" if depth > 1 else text)
    if len(parts) > max_frames:
        parts = (["…"] if elide else []) + parts[-max_frames:]
    return " > ".join(parts)


_WORKER_PASSES: dict[int, str] = {}


@contextlib.contextmanager
def worker_pass(name: str) -> Iterator[None]:
    """Name the pass the current thread runs, for the heartbeat's worker lines.

    One dict store and one pop per pass, on the thread that runs it; the
    heartbeat thread only reads. CPython makes single dict operations
    atomic, so no lock is needed.
    """
    ident = threading.get_ident()
    previous = _WORKER_PASSES.get(ident)
    _WORKER_PASSES[ident] = name
    try:
        yield
    finally:
        if previous is None:
            _WORKER_PASSES.pop(ident, None)
            # A pool thread runs the next pass with nothing of this one's.
            STATUS._counts.pop(ident, None)
        else:
            _WORKER_PASSES[ident] = previous


def _thread_name(ident: int, frame: Any) -> str:
    """The pass a thread runs, else the module of its outermost hypergumbo frame."""
    name = _WORKER_PASSES.get(ident)
    if name is not None:
        return name
    collapsed, _ = _collapsed_frames(frame)
    return str(collapsed[0][0]).split(".", 1)[0]


def _heartbeat_interval() -> tuple[float, bool]:
    """The interval and whether ``HG_HEARTBEAT`` set it explicitly.

    An unparseable value falls back to the default and is not treated as
    explicit, so a typo does not turn heartbeats on for a captured run.
    """
    raw = os.environ.get(_ENV_HEARTBEAT)
    if raw is None:
        return DEFAULT_HEARTBEAT_SECONDS, False
    try:
        return max(0.0, float(raw)), True
    except ValueError:
        return DEFAULT_HEARTBEAT_SECONDS, False


def _write_fd(fd: int, text: str) -> None:
    """Write all of ``text`` to ``fd`` with ``os.write``: unbuffered, no lock."""
    data = text.encode("utf-8", "replace")
    while data:
        data = data[os.write(fd, data):]


def format_bytes(n: int) -> str:
    """``812 KB`` / ``31.2 MB`` / ``1.25 GB``: short enough for a heartbeat line."""
    if n < 1 << 20:
        return f"{n // 1024} KB"
    if n < 1 << 30:
        return f"{n / (1 << 20):.1f} MB"
    return f"{n / (1 << 30):.2f} GB"


class _Count:
    """One thread's place in a counted stage.

    Written only by the thread that runs the stage (``count_step``), read by
    the heartbeat and the ``SIGUSR1`` report. An unlocked read can see
    ``done`` one item ahead of ``bytes_done``; a display tolerates that, and
    a lock per file would not be negligible. ``seen_done``/``seen_at`` are
    the previous beat's reading, written only by ``heartbeat_line``, so the
    rate is over the last interval rather than since the stage began.
    """

    __slots__ = (
        "bytes_done",
        "bytes_total",
        "done",
        "ended",
        "expected",
        "explicit",
        "path",
        "seen_at",
        "seen_done",
        "stage",
        "unit",
    )

    def __init__(
        self, stage: str, unit: str, total: Optional[int],
        bytes_total: Optional[int], explicit: bool,
    ) -> None:
        self.stage = stage
        self.unit = unit
        self.expected = total
        self.bytes_total = bytes_total
        self.explicit = explicit
        self.ended = False
        self.done = 0
        self.bytes_done = 0
        self.path: Any = None
        self.seen_done = 0
        self.seen_at = time.monotonic()

    def progress_text(self, now: float, advance: bool) -> str:
        """``pass 2/2 edges  812/2210 files  31.2 MB/88.0 MB  27.1 files/s``.

        ``advance`` moves the rate's reference point to now: the heartbeat
        does, a ``SIGUSR1`` report does not, so a report between two beats
        does not shorten the next beat's interval.
        """
        if self.ended:
            return f"after {self.stage}: not counted"
        done, bytes_done = self.done, self.bytes_done
        elapsed = now - self.seen_at
        rate = (done - self.seen_done) / elapsed if elapsed > 0 else 0.0
        if advance:
            self.seen_done, self.seen_at = done, now
        if not self.explicit:
            parts = [f"{self.stage} {done} {self.unit} (total and later passes not counted)"]
        elif self.expected is None:
            parts = [self.stage, f"{done} {self.unit} (total not counted)"]
        else:
            parts = [self.stage, f"{done}/{self.expected} {self.unit}"]
        if self.bytes_total is not None:
            parts.append(f"{format_bytes(bytes_done)}/{format_bytes(self.bytes_total)}")
        elif bytes_done:
            parts.append(format_bytes(bytes_done))
        parts.append(f"{rate:.1f} {self.unit}/s")
        return "  ".join(parts)


class _LineClearingStream:
    """``sys.stderr`` during a live run: other writers clear the phase line first.

    Everything not overridden is delegated, so ``isatty``, ``fileno`` and
    ``encoding`` answer for the real stream.
    """

    def __init__(self, status: "RunStatus", inner: IO[str]) -> None:
        self._status = status
        self._inner = inner

    def write(self, text: str) -> int:
        with self._status._lock:
            self._status._clear_drawn()
            return self._inner.write(text)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class RunStatus:
    """The process-wide status of the outermost pipeline run.

    All writes go through one lock, because the heartbeat thread and the
    pipeline thread both write to the same line.
    """

    def __init__(self, stream: Optional[IO[str]] = None) -> None:
        self._stream_override = stream
        self._lock = threading.RLock()
        self._depth = 0
        self._live = False
        self._stream: IO[str] = sys.stderr
        self._start = 0.0
        self._owner_ident = 0
        self._phases: list[tuple[str, float]] = []
        self._detail = ""
        self._drawn = 0
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._counts: dict[int, _Count] = {}

    # -- lifecycle ---------------------------------------------------------

    def begin(self, progress: bool) -> bool:
        """Join the current run, or start one. Returns a token for ``end``.

        A nested call joins whatever run is active, so the depth stays
        balanced however the caller set ``progress``. At depth 0 a run
        starts only if it will show something: a live phase line, or an
        explicitly requested heartbeat.
        """
        with self._lock:
            if self._depth > 0:
                self._depth += 1
                return True
            if not progress:
                return False
            stream = self._stream_override or sys.stderr
            interval, explicit = _heartbeat_interval()
            live = bool(getattr(stream, "isatty", lambda: False)())
            if not live and not explicit:
                return False
            self._depth = 1
            self._stream = stream
            self._live = live
            self._start = time.monotonic()
            self._owner_ident = threading.get_ident()
            self._phases = []
            self._detail = ""
            self._drawn = 0
            self._counts = {}
            if live and stream is sys.stderr:
                sys.stderr = _LineClearingStream(self, stream)
            if interval > 0:
                self._stop.clear()
                self._thread = threading.Thread(
                    target=self._beat, args=(interval,),
                    name="hypergumbo-heartbeat", daemon=True,
                )
                self._thread.start()
            return True

    def end(self, token: bool) -> None:
        """Leave the run; the outermost ``end`` prints the summary."""
        if not token:
            return
        with self._lock:
            self._depth -= 1
            if self._depth > 0:
                return
            thread, self._thread = self._thread, None
            self._stop.set()
        if thread is not None:
            thread.join(timeout=5)
        with self._lock:
            self._counts = {}
            if isinstance(sys.stderr, _LineClearingStream):
                sys.stderr = sys.stderr._inner
            elapsed = time.monotonic() - self._start
            self._write_line(f"Complete in {format_duration(elapsed)}")
            summary = self.slowest_phases(time.monotonic())
            if summary and elapsed >= _SUMMARY_MIN_SECONDS:
                self._write_line(f"Slowest phases: {summary}")

    # -- reporting ---------------------------------------------------------

    def phase(self, label: str) -> None:
        """Enter a new phase. A repeat of the current label is ignored."""
        with self._lock:
            if self._depth == 0:
                return
            if not self._phases or self._phases[-1][0] != label:
                self._phases.append((label, time.monotonic()))
                self._counts.pop(self._owner_ident, None)
            self._detail = ""
            self._redraw()

    def item(self, label: str, current: int, total: int) -> None:
        """Attach a real count to the current phase (``Embedding files 41/53``)."""
        with self._lock:
            if self._depth == 0:
                return
            self._detail = f"{label} {current}/{total}"
            self._redraw()

    # -- counts --------------------------------------------------------------

    def counting(self) -> bool:
        """Whether a run is active, so counts have a reader.

        An unlocked read of an int: a stale answer at a run's edge only
        records or skips one stage's count.
        """
        return self._depth > 0

    def open_stage(
        self, stage: str, unit: str, total: Optional[int],
        bytes_total: Optional[int], explicit: bool = True,
    ) -> _Count:
        """Make ``stage`` the calling thread's count, replacing any earlier one."""
        count = _Count(stage, unit, total, bytes_total, explicit)
        self._counts[threading.get_ident()] = count
        return count

    def count_lines(self, now: float, advance: bool) -> dict[int, str]:
        """Each counted thread's count, as the heartbeat shows it."""
        return {
            ident: count.progress_text(now, advance)
            for ident, count in list(self._counts.items())
        }

    def current_files_report(self) -> str:
        """What ``SIGUSR1`` prints: each counted thread's stage and current item."""
        lines = [f"Current files (SIGUSR1) {self._status_text(time.monotonic())}"]
        # A snapshot taken in C (no Python runs while list() copies the view),
        # so a worker opening a stage cannot change the dict under the sort.
        items = list(self._counts.items())
        for ident, count in sorted(items, key=lambda kv: _WORKER_PASSES.get(kv[0], "")):
            name = _WORKER_PASSES.get(ident) or (
                "main" if ident == self._owner_ident else f"thread {ident}"
            )
            where = (
                "(between counted stages)" if count.ended
                else str(count.path) if count.path is not None
                else "(no item started yet)"
            )
            lines.append(f"{_WORKER_INDENT}{name}  {count.stage}  {where}")
        if len(lines) == 1:
            lines.append(f"{_WORKER_INDENT}no thread is in a counted stage")
        return "\n".join(lines)

    def _on_signal(self, signum: int, frame: Any) -> None:
        """The ``SIGUSR1`` handler: runs on the main thread, between bytecodes.

        It can interrupt the main thread anywhere, including inside a write to
        ``sys.stderr`` (CPython's buffered writer then raises "reentrant call"
        on a second write from the same thread) and while the main thread or
        the heartbeat thread holds ``_lock``. So it touches neither: the
        report goes to file descriptor 2 with ``os.write``, which has no
        buffer and no lock, and it reads the counts unlocked, as the
        heartbeat does. Serving a flag from the heartbeat thread instead was
        rejected: that thread exists only when ``HG_HEARTBEAT`` is above 0,
        and it answers only at its next beat. Nothing the handler does may
        raise into the interrupted code, so a failure (a closed descriptor)
        is dropped: a status report is not worth a crashed run.
        """
        try:
            report = (
                self.current_files_report() if self._depth > 0
                else self.idle_report()
            )
            lead = "\n" if self._drawn else ""
            _write_fd(2, f"{lead}{report}\n")
        except Exception:
            pass

    def idle_report(self) -> str:
        """What ``SIGUSR1`` prints when no run is counting: why, and where
        each thread is.

        No counts are kept outside a run: keeping them would cost a ``stat``
        per file at each stage's start on every run, for a report nobody
        asked for. The stacks cost nothing until the signal arrives.
        """
        lines = [
            "hypergumbo (SIGUSR1): no file counts are kept now. They are kept "
            "while an analysis runs with progress on: stderr a terminal, or "
            "HG_HEARTBEAT=<seconds> set."
        ]
        main = threading.main_thread().ident
        workers: list[str] = []
        for ident, frame in sys._current_frames().items():
            if ident == main:
                stack = abridged_stack(frame, _MAIN_FRAMES)
                if stack:
                    lines.append(f"{_WORKER_INDENT}main  {stack}")
            else:
                stack = abridged_stack(frame, 1, elide=False)
                if stack:
                    workers.append(f"{_WORKER_INDENT}{_thread_name(ident, frame)}  {stack}")
        return "\n".join(lines + sorted(workers))

    # -- rendering ---------------------------------------------------------

    def _status_text(self, now: float) -> str:
        text = f"[{format_duration(now - self._start):>6}]"
        if self._phases:
            label, since = self._phases[-1]
            text += f" {label} ({format_duration(now - since)})"
        if self._detail:
            text += f" · {self._detail}"
        return text

    def slowest_phases(self, now: float) -> str:
        """The longest phases, by total time spent under each label."""
        totals: dict[str, float] = {}
        bounds = [since for _, since in self._phases[1:]] + ([now] if self._phases else [])
        for (label, since), until in zip(self._phases, bounds, strict=True):
            totals[label] = totals.get(label, 0.0) + until - since
        longest = sorted(totals.items(), key=lambda kv: -kv[1])[:_SUMMARY_PHASES]
        return ", ".join(f"{label} {format_duration(secs)}" for label, secs in longest)

    def heartbeat_line(self, now: float) -> str:
        """The status line, then one indented line per busy pool worker.

        A counted thread's line carries its count before its stack, and a
        named pass with no count says ``not counted`` (``_Count.describe``).
        The status line carries the run thread's abridged stack after
        ``main``, named by its pass when it is running one itself (a serial
        linker), and before the stack the memory headroom (``mem free 3.2
        GB``): the number the memory guard compares with
        ``HYPERGUMBO_MIN_MEMORY_MB``, read once per beat and left out when
        it cannot be read. Workers are sorted by pass name and capped at
        ``_MAX_WORKER_LINES``, the rest folded into ``+N more``.
        """
        frames = sys._current_frames()
        counts = self.count_lines(now, advance=True)
        line = self._status_text(now)
        if self._owner_ident in counts:
            line += f" · {counts[self._owner_ident]}"
        headroom = available_memory_mb()
        if headroom is not None:
            line += f" · mem free {format_headroom(headroom)}"
        owner = frames.get(self._owner_ident)
        if owner is not None:
            stack = abridged_stack(owner, _MAIN_FRAMES)
            if stack:
                main = _WORKER_PASSES.get(self._owner_ident)
                line += f" | main ({main}): {stack}" if main else f" | main: {stack}"
        me = threading.get_ident()
        workers: list[tuple[str, str]] = []
        for ident, frame in frames.items():
            if ident in (self._owner_ident, me):
                continue
            stack = abridged_stack(frame, 1, elide=False)
            if stack:
                if ident in counts:
                    stack = f"{counts[ident]}  | {stack}"
                elif ident in _WORKER_PASSES:
                    stack = f"not counted  | {stack}"
                workers.append((_thread_name(ident, frame), stack))
        workers.sort()
        shown = workers[:_MAX_WORKER_LINES]
        width = max((len(name) for name, _ in shown), default=0)
        lines = [line] + [
            f"{_WORKER_INDENT}{name:<{width}}  {stack}" for name, stack in shown
        ]
        if len(workers) > len(shown):
            lines.append(f"{_WORKER_INDENT}+{len(workers) - len(shown)} more")
        return "\n".join(lines)

    def _redraw(self) -> None:
        if not self._live:
            return
        text = self._status_text(time.monotonic())
        pad = " " * max(0, self._drawn - len(text))
        self._stream.write(f"\r{text}{pad}")
        self._stream.flush()
        self._drawn = len(text)

    def _clear_drawn(self) -> None:
        if self._drawn:
            self._stream.write("\r" + " " * self._drawn + "\r")
            self._drawn = 0

    def _write_line(self, text: str) -> None:
        """A permanent line: clear the phase line, write, then redraw it."""
        if self._live:
            first, _, rest = text.partition("\n")
            pad = " " * max(0, self._drawn - len(first))
            tail = f"\n{rest}" if rest else ""
            self._stream.write(f"\r{first}{pad}{tail}\n")
            self._drawn = 0
        else:
            self._stream.write(f"{text}\n")
        self._stream.flush()

    def _beat(self, interval: float) -> None:
        while not self._stop.wait(interval):
            with self._lock:
                if self._depth == 0:  # pragma: no cover - end() races the wait
                    return
                self._write_line(self.heartbeat_line(time.monotonic()))
                self._redraw()


STATUS = RunStatus()


def _status_after_fork() -> None:
    """In a forked child (``forked_workers``): a new lock, since the
    heartbeat thread may have held the old one at the fork and does not
    exist here to release it; and no live line, which is the parent's."""
    STATUS._lock = threading.RLock()
    STATUS._live = False


if hasattr(os, "register_at_fork"):  # pragma: no branch - every POSIX Python
    os.register_at_fork(after_in_child=_status_after_fork)


def begin(progress: bool) -> bool:
    """Module-level ``RunStatus.begin`` on the process-wide status."""
    return STATUS.begin(progress)


def end(token: bool) -> None:
    """Module-level ``RunStatus.end`` on the process-wide status."""
    STATUS.end(token)


def phase(label: str) -> None:
    """Module-level ``RunStatus.phase`` on the process-wide status.

    A phase boundary is also where the run checks its memory headroom
    (``memory_headroom.check_memory_pressure``), whether or not a status run
    is showing: the survey's and the sketch's phases all pass here.
    """
    check_memory_pressure(phase=label)
    STATUS.phase(label)


def current_pass() -> str:
    """The pass the calling thread runs (``worker_pass``), or ``""``."""
    return _WORKER_PASSES.get(threading.get_ident(), "")


def item(label: str, current: int, total: int) -> None:
    """Module-level ``RunStatus.item`` on the process-wide status."""
    STATUS.item(label, current, total)


def stage_begin(
    stage: str,
    paths: Optional[Sequence[Any]] = None,
    *,
    total: Optional[int] = None,
    bytes_total: Optional[int] = None,
    unit: str = "files",
) -> None:
    """Start counting the calling thread's ``stage`` for the heartbeat.

    ``paths`` gives the total and, by one ``stat`` each, the bytes total;
    otherwise ``total``/``bytes_total`` are given directly (``None`` is shown
    as not counted). Each finished item is counted with ``count_step``. The
    stage lasts until ``stage_end``, the next ``stage_begin`` on the thread,
    the end of the thread's pass (``worker_pass``) or, on the run's own
    thread, the next phase; a begin/end pair rather than a ``with`` block, so
    a pass loop is not re-indented to be counted. Does nothing, the ``stat``
    calls included, when no run is active.
    """
    if not STATUS.counting():
        return
    if paths is not None:
        total = len(paths)
        bytes_total = 0
        for path in paths:
            try:
                bytes_total += os.stat(path).st_size
            except OSError:
                pass  # the pass records the unreadable file itself
    STATUS.open_stage(stage, unit, total, bytes_total)


def stage_end() -> None:
    """The calling thread is past its stage: its line says so, not a full count."""
    count = STATUS._counts.get(threading.get_ident())
    if count is not None:
        count.ended = True


def count_step(path: Any, nbytes: int = 0) -> None:
    """One item of the calling thread's open stage is started; ``path`` is current.

    ``nbytes`` is the item's size; ``-1`` asks for one ``stat`` of ``path``,
    taken only while a stage is open, for a loop that never holds the bytes
    (the python analyzer reads each file inside its own helper).
    """
    count = STATUS._counts.get(threading.get_ident())
    if count is not None and not count.ended:
        if nbytes < 0:
            try:
                nbytes = os.stat(path).st_size
            except OSError:
                nbytes = 0
        count.done += 1
        count.bytes_done += nbytes
        count.path = path


def count_parsed(path: Any, nbytes: int) -> None:
    """A file was parsed: counted when no explicit stage counts this thread.

    Called from ``record_partial_parse``, which every analyzer with its own
    file loop calls once per file it parses. A thread in an explicit stage
    counts by its own ``count_step``, so this is then a no-op; otherwise the
    file goes into an implicit ``parsed`` stage: nobody knows its total, nor
    when the analyzer moves on to a later pass over the parsed files, and the
    line says both.
    """
    if not STATUS.counting():
        return
    ident = threading.get_ident()
    count = STATUS._counts.get(ident)
    if count is not None and count.explicit:
        if not count.ended:
            return
        count = None
    if count is None:
        count = STATUS.open_stage("parsed", "files", None, None, explicit=False)
    count.done += 1
    count.bytes_done += nbytes
    count.path = path


def _on_sigusr1(signum: int, frame: Any) -> None:
    """The process's ``SIGUSR1`` handler: the process-wide status answers."""
    STATUS._on_signal(signum, frame)


def install_sigusr1() -> tuple[bool, Any]:
    """Take ``SIGUSR1`` for the life of a CLI command; returns the token for
    ``restore_sigusr1``.

    Called by ``cli.main`` only, so a library caller's signals are never
    touched, and only on the main thread of a process that has the signal
    (``signal.signal`` raises elsewhere; Windows has no ``SIGUSR1``). Taken
    for the whole command rather than for a status run: the default action
    of ``SIGUSR1`` terminates the process, and a command spends time outside
    any run (progress off, or after the run, writing artifacts), where a
    signal the README tells people to send must not kill it.
    """
    sig = getattr(signal, "SIGUSR1", None)
    if sig is None or threading.current_thread() is not threading.main_thread():
        return False, None
    try:
        previous = signal.signal(sig, _on_sigusr1)
    except (ValueError, OSError):  # pragma: no cover - embedded interpreter
        return False, None
    return True, previous


def restore_sigusr1(token: tuple[bool, Any]) -> None:
    """Put back the handler ``install_sigusr1`` replaced (the default when
    the previous one was installed from C and reads as None)."""
    installed, previous = token
    if not installed:
        return
    signal.signal(signal.SIGUSR1, previous if previous is not None else signal.SIG_DFL)


def reports_run(fn: _F) -> _F:
    """Bracket a pipeline entry point in ``begin``/``end``, ``end`` in a ``finally``.

    The wrapped function must take a ``progress`` parameter; its value, from
    the call or the default, decides whether a run starts at depth 0.
    """
    sig = inspect.signature(fn)
    default = sig.parameters["progress"].default

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        progress = sig.bind_partial(*args, **kwargs).arguments.get(
            "progress", default,
        )
        token = begin(bool(progress))
        try:
            return fn(*args, **kwargs)
        finally:
            end(token)

    return wrapper  # type: ignore[return-value]
