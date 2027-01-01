# SPDX-License-Identifier: AGPL-3.0-or-later
"""pytest plugin: ``--run-outcome=PATH`` writes what the run was to run and how it ended.

WHY. The junit report lists the tests that reported. It cannot say a test
file ran COMPLETELY, and four things make the difference invisible in it: a
run stopped before its end (``--fail-grace`` puts the exit status back to 1,
so the status does not tell either), a ``-k`` / ``-m`` / ``--deselect`` filter
or a deselecting plugin, a count stop (``-x``, ``--maxfail``), and an xdist
worker that died. In each, a file's reported tests can all have passed while
others of it never ran. Anything that later treats "this file passed" as a
fact (the run records, and what reads them) needs the missing half.

WHAT IT WRITES, as one JSON object at the end of the session:

``to_run``           how many tests were left to run after every deselection,
                     as the session collected them (``null``: collection
                     never finished)
``not_reported``     the node ids among them that no report arrived for,
                     sorted (``null`` with ``to_run``). Counted here, from the
                     session's own ids, so nothing has to match these ids
                     against another report's spelling of them.
``deselected``       the node ids any filter or plugin deselected, sorted
``stopped``          the reason the session was told to stop before its end
                     (pytest's own words, or the plugin's that stopped it),
                     ``"interrupted"`` for a keyboard interrupt, else ``null``
``crashed_workers``  how many xdist workers went down with an error
``exitstatus``       the status the session ended with, before any plugin
                     that runs later rewrites it
``failed_after_s``   for each test with a failed report, the seconds from the
                     session's start to the first one (its collection
                     included: it is the wait as the caller had it). A file
                     that could not be collected is in it under its own path:
                     it has no test to report, and it is a failure of the run.
``session_s``        the seconds from the session's start to its end
``workers_s``        the seconds to the last xdist worker being ready (``null``
                     without xdist)
``collected_s``      the seconds to the end of collection, the last worker's
                     under xdist (``null``: it never finished)
``last_report_s``    the seconds to the last test report (``null``: none came).
                     What follows it is the end of the run: combining coverage.

WHO KNOWS WHAT. Under xdist the controller collects nothing: each worker
collects and deselects, reports its final ids to the controller
(``pytest_xdist_node_collection_finished``) and hands back what it deselected
when it goes down (``workeroutput``). Every worker collects the same tests, so
the first report is the list and the deselections are a union. Without xdist
one process sees all of it.

Use: ``PYTHONPATH=scripts/pytest_plugins pytest -p pytest_run_outcome
--run-outcome=out.json``. Writes nothing unless the option is given.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional

import pytest

_WORKER_KEY = "run_outcome_deselected"


def pytest_addoption(parser: Any) -> None:
    parser.addoption(
        "--run-outcome", default=None, metavar="PATH",
        help="write what the run was to run and how it ended to this JSON file",
    )


class _Deselections:
    """An xdist worker's part: remember what was deselected, hand it back."""

    def __init__(self) -> None:
        self.deselected: set[str] = set()

    def pytest_deselected(self, items: Any) -> None:
        self.deselected.update(item.nodeid for item in items)

    def pytest_sessionfinish(self, session: Any) -> None:
        session.config.workeroutput[_WORKER_KEY] = sorted(self.deselected)


class RunOutcome(_Deselections):
    """The part of the process that owns the session."""

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        self.to_run: Optional[list[str]] = None
        self.reported: set[str] = set()
        self.crashed_workers = 0
        self.interrupted = False
        self.started = time.monotonic()
        self.failed_after_s: dict[str, float] = {}
        self.reached_s: dict[str, float] = {}

    def _reached(self, point: str) -> None:
        """The latest time ``point`` was reached: each worker reaches it."""
        self.reached_s[point] = round(time.monotonic() - self.started, 1)

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodeready(self, node: Any) -> None:
        # A worker that replaces a dead one is ready in the middle of the tests.
        if "collected_s" not in self.reached_s:
            self._reached("workers_s")

    def pytest_collection_finish(self, session: Any) -> None:
        # An xdist controller's own session holds no items: its workers report.
        if session.config.pluginmanager.get_plugin("dsession") is None:
            self.to_run = [item.nodeid for item in session.items]
            self._reached("collected_s")

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_node_collection_finished(self, node: Any, ids: Any) -> None:
        if self.to_run is None:
            self.to_run = list(ids)
        if "last_report_s" not in self.reached_s:
            self._reached("collected_s")

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node: Any, error: Any) -> None:
        if error:
            self.crashed_workers += 1
        self.deselected.update((getattr(node, "workeroutput", None) or {}).get(_WORKER_KEY, ()))

    def pytest_runtest_logreport(self, report: Any) -> None:
        # A test that ran has a "call" report; one skipped or broken in setup
        # has only that phase's. A worker's death is reported as a failure of
        # the test it was running.
        self._reached("last_report_s")
        if report.when == "call" or report.outcome != "passed":
            self.reported.add(report.nodeid)
        if report.outcome == "failed":
            self._time(report.nodeid)

    def pytest_collectreport(self, report: Any) -> None:
        # A module that does not import fails here and nowhere else. Under
        # xdist the controller is handed each worker's failed collect report.
        if report.outcome == "failed":
            self._time(report.nodeid)

    def _time(self, nodeid: str) -> None:
        self.failed_after_s.setdefault(nodeid, round(time.monotonic() - self.started, 1))

    def pytest_keyboard_interrupt(self) -> None:
        self.interrupted = True

    # tryfirst: before a plugin that rewrites the status (the early stop does).
    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session: Any, exitstatus: Any = None) -> None:
        # xdist ends a stopped session by raising pytest's Interrupted, which
        # also fires the keyboard-interrupt hook: the stated reason comes
        # first. The session's own flags carry it with and without xdist (the
        # early stop sets them, and pytest's count stops do).
        stopped = (
            session.shouldfail or session.shouldstop
            or ("interrupted" if self.interrupted else None)
        )
        self.path.write_text(json.dumps({
            "to_run": None if self.to_run is None else len(self.to_run),
            "not_reported": (None if self.to_run is None
                             else sorted(set(self.to_run) - self.reported)),
            "deselected": sorted(self.deselected),
            "stopped": str(stopped) if stopped else None,
            "crashed_workers": self.crashed_workers,
            "exitstatus": int(session.exitstatus if exitstatus is None else exitstatus),
            "failed_after_s": dict(sorted(self.failed_after_s.items())),
            "session_s": round(time.monotonic() - self.started, 1),
            **{point: self.reached_s.get(point)
               for point in ("workers_s", "collected_s", "last_report_s")},
        }))


def pytest_configure(config: Any) -> None:
    if hasattr(config, "workerinput"):
        # Workers are started with the controller's options; only one that
        # was asked for an outcome reports its deselections.
        if config.getoption("--run-outcome"):
            config.pluginmanager.register(_Deselections(), "run-outcome-worker")
        return
    path = config.getoption("--run-outcome")
    if path:
        config.pluginmanager.register(RunOutcome(Path(path)), "run-outcome")
