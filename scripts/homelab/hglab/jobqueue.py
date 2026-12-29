# SPDX-License-Identifier: AGPL-3.0-or-later
"""The queue between the ``post-receive`` hook and the worker: one file for each entry.

The hook runs while ``git push`` waits, so all it does is write one small file and
return. A file is written beside the queue and renamed into it, so the worker never
reads half an entry; its name begins with the time it was written, to the nanosecond,
so sorting the names is the order of arrival.

An entry is a JSON object with a ``kind``:

* ``branch``    a branch was pushed: ``branch``, ``tip``, ``pusher``
* ``approval``  the owner pushed an approval: ``ref``, ``commit``, ``pusher``. The
  worker answers it by taking up again every branch that was waiting for one.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def queue_dir(state_dir: Path) -> Path:
    return state_dir / "queue"


def enqueue(state_dir: Path, entry: dict[str, Any]) -> Path:
    directory = queue_dir(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.time_ns()
    name = f"{stamp:020d}-{os.getpid()}.json"
    tmp = directory / f".{name}.tmp"
    tmp.write_text(json.dumps({**entry, "queued_at": stamp / 1e9}, sort_keys=True) + "\n",
                   encoding="utf-8")
    target = directory / name
    os.replace(tmp, target)
    return target


def pending(state_dir: Path) -> list[Path]:
    """The entries waiting, oldest first."""
    directory = queue_dir(state_dir)
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir()
                  if p.suffix == ".json" and not p.name.startswith("."))


def read(path: Path) -> dict[str, Any]:
    entry: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return entry


def append_record(path: Path, record: dict[str, Any]) -> None:
    """Append one JSON line to a record file (the worker's log, the approvals' record)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, sort_keys=True) + "\n")


def read_records(path: Path) -> list[dict[str, Any]]:
    """The records of a record file. A line that is not a JSON object (a write cut
    short) is passed over: one bad line must not stop every reader of the file."""
    if not path.is_file():
        return []
    records = []
    for line in path.read_text(encoding="utf-8", errors="replace").split("\n"):
        try:
            record = json.loads(line) if line.strip() else None
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records
