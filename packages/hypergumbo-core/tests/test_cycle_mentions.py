# SPDX-License-Identifier: AGPL-3.0-or-later
"""Item rows of the cycle log: when a tracker item was mentioned after it was filed.

The owner's rule (2026-11-30): an item whose id appears in the session
transcripts at two or more timestamps later than its own ``created`` time
gets a row: when it was filed and its first ten such mentions. What is pinned:

* a mention is one transcript entry; two entries are two mentions, one entry
  naming the id twice is one; a mention at or before ``created`` is not one;
* the copy types (``api-request-blob``, ``last-prompt``) are not mentions;
* who wrote each mention is kept (``human``, ``assistant``, ``tool_result``...);
* a full id names one item; a short id shared by two items counts for each
  item it could mean and the rows say so;
* an item gains a row at 2, 3, ... 10 mentions and never after;
* archived (gzipped) transcripts are read once, a live one from where the
  last read stopped, and a replaced one again from its start;
* the items come from ``scripts/tracker --json list``, asked again only when
  an id nobody knows appears.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from hypergumbo_core import cycle_mentions
from hypergumbo_core.cycle_mentions import Item, collect_mentions, items_from_tracker

SINOT = "WI-sinot-firoj-zaruf-pohir-kazum-butuj-pisig-losun"
JIZOS_A = "WI-jizos-tajib-vanav-ludol-hifih-kujom-zasul-tobij"
JIZOS_B = "WI-jizos-tobuv-mupiz-jalij-kahim-vofut-sunal-pulof"


def _entry(ts: str, kind: str, text: str, **extra: object) -> dict:
    if kind == "assistant":
        return {"type": "assistant", "timestamp": ts,
                "message": {"content": [{"type": "text", "text": text}]}}
    if kind == "tool_result":
        return {"type": "user", "timestamp": ts, "toolUseResult": {},
                "message": {"content": [{"type": "tool_result", "content": text}]}}
    if kind == "human":
        return {"type": "user", "timestamp": ts, "message": {"content": text}, **extra}
    return {"type": kind, "timestamp": ts, "content": text, **extra}


def _write(path: Path, entries: list[dict], *, gz: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = "".join(json.dumps(e) + "\n" for e in entries).encode()
    if gz:
        with gzip.open(path, "wb") as fh:
            fh.write(data)
    else:
        path.write_bytes(data)


def _append(path: Path, entries: list[dict]) -> None:
    with path.open("a") as fh:
        fh.writelines(json.dumps(e) + "\n" for e in entries)


ITEMS = [
    Item(SINOT, "2026-11-30T20:47:50Z"),
    Item(JIZOS_A, "2026-11-24T20:45:58Z"),
    Item(JIZOS_B, "2026-11-28T10:00:00Z"),
    Item("WI-lonel-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg", "2026-11-01T00:00:00Z"),
]


class _Loader:
    def __init__(self, items: list[Item]) -> None:
        self.items = items
        self.calls = 0

    def __call__(self) -> list[Item]:
        self.calls += 1
        return list(self.items)


@pytest.fixture
def world(tmp_path: Path) -> dict:
    agent = tmp_path / "repo" / ".agent"
    _write(agent / ".archived-transcripts" / "20261130T054644Z" / "transcript.jsonl.gz", [
        # Before the item was filed: an id collision or a reuse, not a mention.
        _entry("2026-11-30T20:00:00.000Z", "assistant", "about WI-sinot"),
        _entry("2026-11-30T20:47:51.000Z", "tool_result", f"added {SINOT}"),
        # One entry naming the id twice is one mention.
        _entry("2026-11-30T20:48:00.000Z", "assistant", "filed WI-sinot (WI-sinot)"),
        # Copies of earlier text under a later time are not mentions.
        _entry("2026-11-30T20:49:00.000Z", "api-request-blob", "WI-sinot"),
        _entry("2026-11-30T20:49:01.000Z", "last-prompt", "WI-sinot"),
        # The short id WI-jizos is two items; the full id is one of them.
        _entry("2026-11-29T09:00:00.000Z", "assistant", f"{JIZOS_A} and WI-jizos"),
        _entry("2026-11-29T09:10:00.000Z", "attachment", "WI-jizos"),
        # Only once after filing: no row.
        _entry("2026-11-29T09:02:00.000Z", "assistant", "WI-lonel"),
        # An id of no item.
        _entry("2026-11-29T09:03:00.000Z", "assistant", "WI-zzzzz WI-zzzzz-yyyyy"),
        {"type": "assistant", "message": {"content": "WI-sinot but no timestamp"}},
        _entry("2026-11-30T20:50:00.000Z", "assistant", "no id here"),
    ], gz=True)
    live = agent / ".current_session_transcript.abc.jsonl"
    _write(live, [
        _entry("2026-11-30T21:30:00.000Z", "human", "re WI-sinot what do you recommend"),
        _entry("2026-11-30T21:31:00.000Z", "human", "WI-sinot", isMeta=True),
        _entry("2026-11-30T21:32:00.000Z", "human", "WI-sinot", isCompactSummary=True),
        _entry("2026-11-30T21:33:00.000Z", "queue-operation", "ok WI-sinot"),
    ])
    (agent / "torn.txt").write_text("not a transcript")
    return {"repo": tmp_path / "repo", "agent": agent, "live": live,
            "log": tmp_path / "cycle_log.jsonl", "loader": _Loader(ITEMS)}


def _collect(w: dict) -> int:
    return collect_mentions(repo=w["repo"], log=w["log"], load_items=w["loader"])


def _items(w: dict) -> dict[str, list[dict]]:
    got: dict[str, list[dict]] = {}
    for line in w["log"].read_text().splitlines():
        row = json.loads(line)
        if row["row"] == "item":
            got.setdefault(row["id"], []).append(row)
    return got


def test_an_item_mentioned_after_it_was_filed_gets_its_mentions_and_their_writers(
        world: dict) -> None:
    _collect(world)
    (row,) = _items(world)[SINOT]
    assert row["filed"] == "2026-11-30T20:47:50Z"
    assert row["short_id"] == "WI-sinot" and row["short_id_shared"] is False
    assert row["mentions"] == 6
    got = [(row[f"mention_{n}"], row[f"mention_{n}_by"]) for n in range(1, 7)]
    assert got == [
        ("2026-11-30T20:47:51.000Z", "tool_result"),
        ("2026-11-30T20:48:00.000Z", "assistant"),
        ("2026-11-30T21:30:00.000Z", "human"),
        ("2026-11-30T21:31:00.000Z", "meta"),
        ("2026-11-30T21:32:00.000Z", "summary"),
        ("2026-11-30T21:33:00.000Z", "queue-operation"),
    ]
    assert row["mention_7"] is None and row["mention_10_by"] is None


def test_a_short_id_counts_for_each_item_it_could_mean_and_a_full_id_for_one(
        world: dict) -> None:
    _collect(world)
    items = _items(world)
    (a,) = items[JIZOS_A]
    assert a["short_id_shared"] is True
    assert [a["mention_1"], a["mention_2"]] == [
        "2026-11-29T09:00:00.000Z", "2026-11-29T09:10:00.000Z"]
    (b,) = items[JIZOS_B]
    assert b["mentions"] == 2, "the short id at 09:00 and 09:10; the full id is A's"
    assert "WI-lonel-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg" not in items, "one mention"


def test_ten_mentions_within_five_minutes_of_the_first_are_a_burst_and_get_no_row(
        world: dict) -> None:
    """Owner, 2026-12-01: filing an item can itself mention it ten times; a row
    whose first and tenth mention are under five minutes apart is left out."""
    world["loader"].items.append(Item("WI-burst-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg",
                                      "2026-11-30T22:00:00Z"))
    _append(world["live"], [_entry(f"2026-11-30T22:00:{s:02d}.000Z", "tool_result",
                                   "WI-burst") for s in range(1, 11)])
    _collect(world)
    assert "WI-burst-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg" not in _items(world)
    _append(world["live"], [_entry("2026-11-30T23:00:00.000Z", "assistant", "WI-burst")])
    _collect(world)
    assert "WI-burst-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg" not in _items(world), (
        "the first ten are fixed: a later mention is an eleventh")


def test_a_burst_of_fewer_than_ten_waits_for_a_mention_five_minutes_on(world: dict) -> None:
    """With fewer than ten mentions the last one held stands in for the tenth."""
    world["loader"].items.append(Item("WI-pairs-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg",
                                      "2026-11-30T22:00:00Z"))
    _append(world["live"], [_entry("2026-11-30T22:00:01.000Z", "assistant", "WI-pairs"),
                            _entry("2026-11-30T22:00:02.000Z", "tool_result", "WI-pairs")])
    _collect(world)
    assert "WI-pairs-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg" not in _items(world)
    _append(world["live"], [_entry("2026-11-30T22:04:59.000Z", "assistant", "WI-pairs")])
    _collect(world)
    assert "WI-pairs-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg" not in _items(world), (
        "4 min 58 s after the first: still a burst")
    _append(world["live"], [_entry("2026-11-30T22:05:01.000Z", "assistant", "WI-pairs")])
    _collect(world)
    (row,) = _items(world)["WI-pairs-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg"]
    assert row["mentions"] == 4 and row["mention_4"] == "2026-11-30T22:05:01.000Z"


def test_a_row_is_added_at_each_new_mention_up_to_ten_and_never_after(world: dict) -> None:
    assert _collect(world) == 3
    assert _collect(world) == 0, "nothing new"
    _append(world["live"], [_entry(f"2026-11-30T22:{m:02d}:00.000Z", "assistant", "WI-sinot")
                            for m in range(3)])
    assert _collect(world) == 1, "one row at 9 mentions, not one per mention"
    _append(world["live"], [_entry(f"2026-11-30T23:{m:02d}:00.000Z", "assistant", "WI-sinot")
                            for m in range(5)])
    assert _collect(world) == 1
    rows = _items(world)[SINOT]
    assert [r["mentions"] for r in rows] == [6, 9, 10]
    assert rows[-1]["mention_10"] == "2026-11-30T23:00:00.000Z"
    _append(world["live"], [_entry("2026-12-01T00:00:00.000Z", "assistant", "WI-sinot")])
    assert _collect(world) == 0, "ten is the last row"


def test_an_archive_is_read_once_and_a_live_file_from_where_it_stopped(
        world: dict, monkeypatch) -> None:
    _collect(world)
    reads: list[tuple[str, int]] = []
    real = cycle_mentions._scan

    def spy(path: Path, start: int, *args: object) -> object:
        reads.append((path.name, start))
        return real(path, start, *args)

    monkeypatch.setattr(cycle_mentions, "_scan", spy)
    _collect(world)
    assert reads == [], "nothing changed: nothing read"
    size = world["live"].stat().st_size
    _append(world["live"], [_entry("2026-11-30T22:00:00.000Z", "assistant", "WI-sinot")])
    _collect(world)
    assert reads == [(world["live"].name, size)]


def test_a_torn_line_waits_and_an_unreadable_one_is_skipped(world: dict) -> None:
    _collect(world)
    with world["live"].open("a") as fh:
        fh.write('{"type": "assistant", "timestamp": "2026-11-30T22:00:00.000Z", WI-sinot\n')
        fh.write(json.dumps({"timestamp": "2026-11-30T22:01:00.000Z", "x": "WI-sinot"}) + "\n")
        fh.write('{"type": "assistant", "timestamp": "2026-11-30T22:02:00.000Z", "c": "WI-si')
    _collect(world)
    rows = _items(world)[SINOT]
    assert rows[-1]["mentions"] == 7, "only the whole, readable entry at 22:01"
    assert rows[-1]["mention_7_by"] == "untyped"
    with world["live"].open("a") as fh:
        fh.write('not"}\n')
    _collect(world)
    assert _items(world)[SINOT][-1]["mentions"] == 8, "the torn line, once whole"


def test_a_transcript_that_is_gone_leaves_the_index(world: dict) -> None:
    _collect(world)
    world["live"].unlink()
    assert _collect(world) == 0
    index = json.loads(Path(f"{world['log']}.mentions.json").read_text())
    assert [Path(p).name for p in index["files"]] == ["transcript.jsonl.gz"]


def test_a_replaced_live_file_is_read_again_from_its_start(world: dict) -> None:
    _collect(world)
    _write(world["live"], [_entry("2026-11-30T22:00:00.000Z", "assistant", "WI-sinot")])
    _collect(world)
    (row,) = _items(world)[SINOT]
    assert row["mentions"] == 6, "the old live file's mentions are gone with it; none added"
    _write(world["live"], [_entry(f"2026-11-30T22:0{m}:00.000Z", "assistant", "WI-sinot")
                           for m in range(5)])
    _collect(world)
    assert [r["mentions"] for r in _items(world)[SINOT]] == [6, 7]


def test_the_tracker_is_asked_again_only_for_an_id_nobody_knows(world: dict) -> None:
    _collect(world)
    assert world["loader"].calls == 1
    _append(world["live"], [_entry("2026-11-30T22:00:00.000Z", "assistant", "WI-sinot")])
    _collect(world)
    assert world["loader"].calls == 1, "a known id needs no tracker"
    world["loader"].items.append(Item("WI-newid-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg",
                                      "2026-11-30T22:00:00Z"))
    _append(world["live"], [_entry(f"2026-11-30T22:{m}0:00.000Z", "assistant", "WI-newid")
                            for m in (1, 2)])
    _collect(world)
    assert world["loader"].calls == 2
    assert "WI-newid-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg" in _items(world)
    _append(world["live"], [_entry("2026-11-30T22:30:00.000Z", "assistant", "WI-zzzzz")])
    _collect(world)
    assert world["loader"].calls == 2, "an id already asked about is not asked about again"


def test_a_lost_index_is_rebuilt_without_repeating_rows(world: dict) -> None:
    _collect(world)
    before = world["log"].read_text()
    Path(f"{world['log']}.mentions.json").unlink()
    assert _collect(world) == 0
    assert world["log"].read_text() == before


def test_no_transcripts_and_no_items_collect_nothing(tmp_path: Path) -> None:
    assert collect_mentions(repo=tmp_path, log=tmp_path / "log.jsonl",
                            load_items=_Loader([])) == 0


def test_the_items_come_from_the_trackers_json_list(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    tracker = scripts / "tracker"
    tracker.write_text("#!/usr/bin/env bash\n"
                       "[[ \"$1 $2\" == '--json list' ]] || exit 9\n"
                       f"echo '{json.dumps([{'id': SINOT, 'created_at': '2026-11-30T20:47:50Z'}, {'id': 'WI-x', 'created_at': None}])}'\n")
    tracker.chmod(0o755)
    assert items_from_tracker(tmp_path)() == [Item(SINOT, "2026-11-30T20:47:50Z")]
    tracker.write_text("#!/usr/bin/env bash\nexit 1\n")
    assert items_from_tracker(tmp_path)() == [], "a tracker that fails knows no items"
    tracker.write_text("#!/usr/bin/env bash\necho not json\n")
    assert items_from_tracker(tmp_path)() == []
    tracker.unlink()
    assert items_from_tracker(tmp_path)() == [], "no tracker here"
