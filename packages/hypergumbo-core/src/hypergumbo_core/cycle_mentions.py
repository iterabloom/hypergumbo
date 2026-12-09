# SPDX-License-Identifier: AGPL-3.0-or-later
"""Item rows of the cycle log: when a tracker item was mentioned after it was filed.

WHY THIS EXISTS. The cycle log's merge rows (``cycle_log.py``) time a change
from its first commit, and agents commit late, so they do not say when work
on an item began. The session transcripts do: they are timestamped entry by
entry and name tracker ids throughout. The owner's rule (2026-11-30): an
item whose id appears in the transcripts at TWO OR MORE timestamps later
than the item's own ``created`` time gets a row holding when it was filed
and its first ten such mentions. The bar of two, and counting only after
``created``, set aside most id collisions and items nobody took up; ten,
not five, because filing an item can itself mention it several times.

THE BURST RULE (owner, 2026-12-01). Two timestamps proved a weak bar: a
tracker command and its output are two, and 3,621 of 3,771 items passed it.
So a row is also left out while its last mention is under five minutes
after its first: for a row of ten, the first and the tenth; for a shorter
row, the last one known, so that a burst of two waits until a mention comes
five minutes or more after the first. The first ten mentions are fixed, so
an item whose ten all fall in one burst never gets a row.

THE ROWS go into the cycle log (``"row": "item"``), which stays
append-only: an item gets a row when it first has two mentions and another
each time it gains one, up to ten (so at most nine rows); a reader takes
an item's last row. Each row: ``id``, ``short_id``, ``short_id_shared``,
``filed``, ``mentions`` (how many of the ten are known), and
``mention_1`` ... ``mention_10`` with ``mention_N_by``.

A MENTION is one transcript entry whose text names the id: two entries are
two mentions, one entry naming it twice is one. Not mentions: entries at or
before ``created``, and the two entry types that re-record earlier text
under a later time (``api-request-blob``, ``last-prompt``). ``mention_N_by``
says who wrote the entry: ``human``, ``assistant``, ``tool_result``,
``meta`` (hook-injected user text), ``summary`` (a compaction summary),
``untyped`` (an older entry with no type), or the entry's own type
(``queue-operation``, ``attachment``, ...), so that a
reader can set aside, say, hook listings without the collection changing.

IDS. A full id (``WI-sinot-firoj-...``) or a prefix of one longer than the
short id names the items it is a prefix of; a short id (``WI-sinot``)
names every item with that short id. Eighty short ids are shared by two
items (2026-11-30), so a short id counts for each item it could mean, and
those items' rows carry ``short_id_shared``.

THE TRANSCRIPTS are the repository's own copies under ``.agent/`` of the
main checkout (the hooks write them there; ``scrub-transcript-corpus``
covers the same set): ``.archived-transcripts/*/*.jsonl.gz``,
``.last_session_transcript.jsonl``, ``.second_to_last_transcript.jsonl``
and the live ``.current_session_transcript.*.jsonl``. An entry found in two
copies is one mention (same timestamp).

CHEAP ENOUGH TO RUN AFTER EVERY TEST RUN. An index beside the log
(``<log>.mentions.json``, a cache: delete it and the next collect rebuilds
it, appending no row twice) holds, per transcript file, its size, mtime,
how far it was read, a hash of its first bytes, and each item's first ten
mentions in it. An archive is read once. A live file is read from where the
last read stopped; one that shrank or whose first bytes changed was
replaced, and is read again from its start. A file that is gone leaves the
index. The items (id and ``created``) come from ``scripts/tracker --json
list`` (3 s for 3,771 items) and are asked for again only when an id
appears that no known item has and that was not asked about before: an
item created since the last ask is new, and a mention of an item created
after it can never count.
"""
from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import os
import re
import subprocess  # nosec B404 -- the repository's own tracker script
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Iterable

from hypergumbo_core.cycle_log import _git_dir, _parse

#: How many mentions an item row holds.
MAX_MENTIONS = 10
#: An item gets a row once it has this many mentions.
MIN_MENTIONS = 2
#: ... and once its last mention held is this long after its first (owner,
#: 2026-12-01): mentions closer together than this are the burst of filing it.
BURST = timedelta(minutes=5)
#: Entry types that re-record earlier text under a later time.
COPIES = frozenset({"api-request-blob", "last-prompt"})
_ID = re.compile(rb"(?<![A-Z])(?:WI|INV)-[a-z]{5}(?:-[a-z]{5})*(?![a-z])")
_HEAD = 4096

Row = dict[str, object]
Mention = tuple[str, str]  # (timestamp as written, who wrote the entry)


@dataclass(frozen=True)
class Item:
    """A tracker item: its full id and when it was filed."""

    id: str
    created: str


def items_from_tracker(root: Path) -> Callable[[], list[Item]]:
    """A loader asking ``<root>/scripts/tracker --json list`` for every item.
    A tracker that is missing, fails or prints something else knows no items."""

    def load() -> list[Item]:
        try:
            done = subprocess.run(  # noqa: S603  # nosec B603
                [str(root / "scripts" / "tracker"), "--json", "list"],
                cwd=str(root), capture_output=True, text=True)
            listed = json.loads(done.stdout) if done.returncode == 0 else []
        except (OSError, ValueError):
            return []
        return [Item(str(i["id"]), str(i["created_at"])) for i in listed
                if isinstance(i, dict) and i.get("id") and i.get("created_at")]

    return load


def _short(item_id: str) -> str:
    return "-".join(item_id.split("-")[:2])


class _Items:
    """The known items, looked up by the id text a transcript holds."""

    def __init__(self, items: Iterable[Item]) -> None:
        self.by_short: dict[str, list[Item]] = {}
        for item in items:
            self.by_short.setdefault(_short(item.id), []).append(item)
        self.created = {i.id: _parse(i.created) for v in self.by_short.values() for i in v}

    def meant(self, token: str) -> list[Item]:
        return [i for i in self.by_short.get(_short(token), [])
                if i.id == token or i.id.startswith(token + "-")]

    def shared(self, item_id: str) -> bool:
        return len(self.by_short.get(_short(item_id), [])) > 1


def _by(entry: Row) -> str:
    kind = entry.get("type")
    if kind != "user":
        return str(kind) if kind else "untyped"
    message = entry.get("message")
    parts = message.get("content") if isinstance(message, dict) else None
    if "toolUseResult" in entry or (isinstance(parts, list) and any(
            isinstance(p, dict) and p.get("type") == "tool_result" for p in parts)):
        return "tool_result"
    if entry.get("isCompactSummary"):
        return "summary"
    return "meta" if entry.get("isMeta") else "human"


def _scan(path: Path, start: int) -> tuple[list[tuple[str, str, str]], int]:
    """([(id text, timestamp, by)], where reading stopped) for the entries of
    ``path`` from byte ``start``. A gzipped file is read whole. A last line
    without its newline is being written and is left for the next read."""
    found: list[tuple[str, str, str]] = []
    with (gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")) as fh:
        if start:
            fh.seek(start)
        stop = start
        for line in fh:
            if not line.endswith(b"\n"):
                break
            stop += len(line)
            tokens = set(_ID.findall(line))
            if not tokens:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if (not isinstance(entry, dict) or entry.get("type") in COPIES
                    or not isinstance(entry.get("timestamp"), str)):
                continue
            by = _by(entry)
            found.extend((t.decode(), entry["timestamp"], by) for t in sorted(tokens))
    return found, stop


def _head_hash(path: Path, length: int) -> str:
    with path.open("rb") as fh:
        return hashlib.sha256(fh.read(length)).hexdigest()


def _transcripts(agent: Path) -> list[Path]:
    found = sorted(agent.glob(".archived-transcripts/*/*.jsonl.gz"))
    found += [p for p in (agent / ".last_session_transcript.jsonl",
                          agent / ".second_to_last_transcript.jsonl") if p.is_file()]
    return found + sorted(agent.glob(".current_session_transcript.*.jsonl"))


def _first_ten(mentions: Iterable[Iterable[str]]) -> list[Mention]:
    """The earliest ten timestamps, one mention each (``by`` of the first
    entry seen at a timestamp found in two copies)."""
    by_stamp: dict[str, str] = {}
    for stamp, by in sorted((str(m[0]), str(m[1])) for m in (list(x) for x in mentions)):
        by_stamp.setdefault(stamp, by)
    return sorted(by_stamp.items())[:MAX_MENTIONS]


def _resolve(found: list[tuple[str, str, str]], items: _Items) -> dict[str, list[Mention]]:
    """Each item's mentions among ``found``: an entry later than the item's
    ``created`` that names it."""
    per_item: dict[str, set[Mention]] = {}
    for token, stamp, by in found:
        when = _parse(stamp)
        for item in items.meant(token):
            created = items.created.get(item.id)
            if when is not None and created is not None and when > created:
                per_item.setdefault(item.id, set()).add((stamp, by))
    return {i: _first_ten(m) for i, m in per_item.items()}


def _unknown(found: list[tuple[str, str, str]], items: _Items, asked: set[str]) -> set[str]:
    return {t for t, _, _ in found if not items.meant(t) and t not in asked}


def _past_the_burst(mentions: list[Mention]) -> bool:
    """Whether the last mention held is :data:`BURST` or more after the first:
    the tenth for a full row, the last one known for a shorter one."""
    first, last = _parse(mentions[0][0]), _parse(mentions[-1][0])
    return first is not None and last is not None and last - first >= BURST


def _logged_counts(log: Path) -> dict[str, int]:
    counts: dict[str, int] = {}
    if log.exists():
        with log.open("rb") as fh:
            for line in fh:
                if b'"row": "item"' not in line:
                    continue
                row = json.loads(line)
                counts[row["id"]] = max(counts.get(row["id"], 0), int(row["mentions"]))
    return counts


def _row(item_id: str, items: _Items, mentions: list[Mention], filed: str) -> Row:
    row: Row = {"row": "item", "id": item_id, "short_id": _short(item_id),
                "short_id_shared": items.shared(item_id), "filed": filed,
                "mentions": len(mentions)}
    for n in range(MAX_MENTIONS):
        stamp, by = mentions[n] if n < len(mentions) else (None, None)
        row[f"mention_{n + 1}"] = stamp
        row[f"mention_{n + 1}_by"] = by
    return row


def collect_mentions(*, repo: Path, log: Path, load_items: Callable[[], list[Item]]) -> int:
    """Append to ``log`` an item row for each item that reached a new count
    of mentions; return how many rows were appended."""
    agent = _git_dir(repo).parent / ".agent"
    index_path = Path(f"{log}.mentions.json")
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(f"{log}.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        index: dict[str, Any]
        try:
            index = json.loads(index_path.read_text())
        except (OSError, ValueError):
            index = {"files": {}, "items": None, "asked": [], "logged": _logged_counts(log)}
        items = _Items(Item(i, c) for i, c in (index["items"] or {}).items())
        asked = set(index["asked"])
        loaded = index["items"] is not None

        def reload() -> None:
            nonlocal items, loaded
            fresh = load_items()
            items, loaded = _Items(fresh), True
            index["items"] = {i.id: i.created for i in fresh}

        files: dict[str, dict[str, Any]] = index["files"]
        for gone in set(files) - {str(p) for p in _transcripts(agent)}:
            del files[gone]
        for path in _transcripts(agent):
            st = path.stat()
            old = files.get(str(path))
            gz = path.suffix == ".gz"
            if old and old["size"] == st.st_size and old["mtime"] == st.st_mtime:
                continue
            fresh_read = (old is None or gz or st.st_size < int(old["offset"])
                          or _head_hash(path, int(old["head_len"])) != old["head"])
            start = 0 if fresh_read or old is None else int(old["offset"])
            found, stop = _scan(path, start)
            if not loaded or _unknown(found, items, asked):
                reload()
                asked |= _unknown(found, items, asked)
            mentions = _resolve(found, items)
            if old is not None and not fresh_read:
                for item_id, earlier in old["items"].items():
                    mentions[item_id] = _first_ten([*mentions.get(item_id, []), *earlier])
            head_len = min(_HEAD, stop)
            files[str(path)] = {"size": st.st_size, "mtime": st.st_mtime, "offset": stop,
                                "head_len": head_len, "head": _head_hash(path, head_len),
                                "items": mentions}

        everything: dict[str, list[Iterable[str]]] = {}
        for entry in files.values():
            for item_id, ms in entry["items"].items():
                everything.setdefault(item_id, []).extend(ms)
        logged: dict[str, int] = index["logged"]
        rows: list[Row] = []
        for item_id in sorted(everything):
            mentions = _first_ten(everything[item_id])
            if (len(mentions) >= MIN_MENTIONS and len(mentions) > logged.get(item_id, 0)
                    and _past_the_burst(mentions)):
                filed = (index["items"] or {}).get(item_id)
                rows.append(_row(item_id, items, mentions, str(filed)))
                logged[item_id] = len(mentions)
        if rows:
            with log.open("a") as fh:
                fh.writelines(json.dumps(r) + "\n" for r in rows)
        index["asked"] = sorted(asked)
        tmp = Path(f"{index_path}.tmp")
        tmp.write_text(json.dumps(index))
        os.replace(tmp, index_path)
        return len(rows)
