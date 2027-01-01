# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether this machine has room for a merge run now, and whether a run failed for want of it.

WHY. The server's scheduled workflows run on the machine the worker runs on, and neither
knows of the other. Each starts a pytest worker per processor, at about 1 GB each. A
merge run beside two legs of the nightly matrix left 500 MB of 16 GB free: hypergumbo
refuses to analyse below 512, and a sound change was called red.

WHAT IS ASKED, in this order (:func:`why_wait`), each from a setting and each left out
when its setting is empty:

1. Is another pipeline running? ``pipelines_check`` prints a line for each of its step
   containers. Between two steps there is none for a moment, so "none" counts only when
   a second look says so too. A check that fails answers nothing: the run is then
   started, and says for itself what is wrong with Docker.
2. Is a scheduled run about to start? One that starts during a merge run is as bad as
   one that is there already, so none is begun within ``scheduled_margin_minutes`` (the
   length of a merge run) before a time in ``scheduled_starts``, nor in the first
   minutes after it, before its first container is up.
3. Is ``run_memory_mb`` of memory available? This catches whatever the first two do not
   know about.

WHO IS ASKED IT. Only a change to code (:func:`hglab.worker.code_changed`): the others
run no tests, need no room, and go past a branch that waits.

A RUN THAT FAILED ALL THE SAME (:func:`out_of_memory`) is read from its log: how many
tests failed, and how many of them because hypergumbo found too little memory.
"""

from __future__ import annotations

import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import Config

MEMINFO = Path("/proc/meminfo")
#: How long a scheduled run may take to show its first container.
STARTING_SECONDS = 180.0
_DAY = 86400.0

_FAILED = re.compile(r"(?:^|\] )(?:FAILED|ERROR) (\S+::.*)$", re.M)
_FOR_MEMORY = re.compile(r" - (?:\w+\.)*MemoryPressureError\b")


def _running(config: Config) -> list[str]:
    try:
        done = subprocess.run(  # noqa: S603 -- the settings' command
            list(config.pipelines_check), capture_output=True, text=True, check=False)
    except OSError:
        return []
    return done.stdout.split("\n")[:-1] if done.returncode == 0 else []


def _another_pipeline(config: Config) -> bool:
    if not config.pipelines_check:
        return False
    if _running(config):
        return True
    time.sleep(config.pipelines_look_seconds)
    return bool(_running(config))


def _scheduled(config: Config, now: float) -> str:
    """The start (``HH:MM``) that ``now`` is too close to, or ``""``."""
    today = now % _DAY
    for start in config.scheduled_starts:
        at = datetime.strptime(start, "%H:%M").replace(tzinfo=timezone.utc)
        since = (today - (at.hour * 3600 + at.minute * 60)) % _DAY
        if since < STARTING_SECONDS or _DAY - since <= config.scheduled_margin_minutes * 60:
            return start
    return ""


def available_mb(meminfo: Path = MEMINFO) -> int | None:
    """Memory that can be had without swapping, or ``None`` where that is not told."""
    try:
        found = re.search(r"^MemAvailable:\s+(\d+) kB", meminfo.read_text(), re.M)
    except OSError:
        return None
    return int(found[1]) // 1024 if found else None


def why_wait(config: Config, now: float | None = None) -> str:
    """Why a run must not start on this machine now, or ``""``. The words do not change
    while the reason stays the same: what is written only when it changes relies on it."""
    if _another_pipeline(config):
        return "another pipeline (a scheduled run) is running on this machine"
    start = _scheduled(config, time.time() if now is None else now)
    if start:
        return f"the scheduled run of {start} UTC is about to start on this machine"
    free = available_mb() if config.run_memory_mb > 0 else None
    if free is not None and free < config.run_memory_mb:
        return f"this machine has less than the {config.run_memory_mb} MB of free memory a run needs"
    return ""


def out_of_memory(log: str) -> tuple[int, int]:
    """``(tests that failed, those of them that failed for want of memory)``, from the
    summary lines pytest ends a run's log with."""
    failed = set(_FAILED.findall(log))
    return len(failed), sum(bool(_FOR_MEMORY.search(line)) for line in failed)
