# SPDX-License-Identifier: MPL-2.0
"""Unread is per reader (ADR-0067 decision 5, ``read_state``).

A message is unread to a reader when it follows the reader's position (its
own last message, or the entry it acknowledged) and someone else wrote it.
Agents acknowledge only by posting; a person also by ``show`` and the TUI's
Mark Read (owner ruling, 2026-12-13).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_tracker.models import CompiledItem, DiscussionEntry
from hypergumbo_tracker.read_state import (
    Reader,
    acknowledge,
    current_reader,
    load_acks,
    read_state_path,
)


def _e(by: str, actor: str, message: str = "m", nonce: str = "",
       tombstoned: bool = False) -> DiscussionEntry:
    return DiscussionEntry(
        by=by, actor=actor, at="2026-01-01T00:00:00Z", message=message,
        nonce=nonce or f"{actor}-{message}", is_tombstoned=tombstoned,
    )


def _item(*entries: DiscussionEntry, item_id: str = "WI-t") -> CompiledItem:
    return CompiledItem(
        id=item_id, kind="work_item", title="T", status="todo_hard",
        discussion=list(entries),
    )


AGENT = Reader(actor="a_agent", by="agent")
OTHER_AGENT = Reader(actor="b_agent", by="agent")
ALICE = Reader(actor="alice", by="human")


class TestTheRule:
    def test_empty(self) -> None:
        assert AGENT.unread(_item()) == []
        assert not AGENT.has_unread(_item())

    def test_a_persons_message_is_unread_to_an_agent_until_it_posts(self) -> None:
        q = _e("human", "alice", "q")
        assert AGENT.unread(_item(q)) == [q]
        assert AGENT.unread(_item(q, _e("agent", "a_agent", "r"))) == []

    def test_several_after_the_agents_last_message(self) -> None:
        q1, q2 = _e("human", "alice", "q1"), _e("human", "alice", "q2")
        item = _item(_e("agent", "a_agent", "r"), q1, q2)
        assert AGENT.unread(item) == [q1, q2]

    def test_never_unread_to_its_author(self) -> None:
        item = _item(_e("human", "alice", "mine"))
        assert ALICE.unread(item, from_persons=False) == []

    def test_each_agent_keeps_its_own_position(self) -> None:
        """Another agent's reply does not answer for this one."""
        q = _e("human", "alice", "q")
        item = _item(q, _e("agent", "b_agent", "r"))
        assert AGENT.unread(item) == [q]
        assert OTHER_AGENT.unread(item) == []

    def test_two_persons_each_see_the_others_messages(self) -> None:
        bob = Reader(actor="bob", by="human")
        item = _item(_e("human", "alice", "hi"))
        assert bob.unread(item) == [item.discussion[0]]
        assert ALICE.unread(item) == []

    def test_from_persons_leaves_out_agents_messages(self) -> None:
        r = _e("agent", "b_agent", "r")
        item = _item(r)
        assert AGENT.unread(item) == []
        assert AGENT.unread(item, from_persons=False) == [r]

    def test_a_deleted_message_is_not_unread(self) -> None:
        item = _item(_e("human", "alice", "gone", tombstoned=True))
        assert AGENT.unread(item) == []

    def test_an_acknowledged_entry_moves_the_position(self) -> None:
        q1, q2 = _e("human", "alice", "q1"), _e("human", "alice", "q2")
        item = _item(q1, q2)
        reader = Reader(actor="bob", by="human", acks={"WI-t": q1.nonce})
        assert reader.unread(item) == [q2]

    def test_an_acknowledged_entry_that_is_gone_is_ignored(self) -> None:
        q = _e("human", "alice", "q")
        reader = Reader(actor="bob", by="human", acks={"WI-t": "cleared"})
        assert reader.unread(_item(q)) == [q]

    def test_the_reader_role(self) -> None:
        assert ALICE.is_person and not AGENT.is_person


class TestStoredAcknowledgements:
    def test_acknowledge_then_load(self, tmp_path: Path) -> None:
        path = tmp_path / "s" / "read_state.json"
        item = _item(_e("human", "alice", "q", nonce="n1"))
        acknowledge(path, [item])
        assert load_acks(path) == {"WI-t": "n1"}
        before = path.stat().st_mtime_ns
        acknowledge(path, [item])  # unchanged: not rewritten
        assert path.stat().st_mtime_ns == before

    def test_items_without_an_entry_or_nonce_are_skipped(self, tmp_path: Path) -> None:
        path = tmp_path / "read_state.json"
        no_nonce = _item(DiscussionEntry(by="human", actor="x", at="", message="m"))
        acknowledge(path, [_item(), no_nonce])
        assert not path.exists()

    @pytest.mark.parametrize("text", ["not json", "[1, 2]", '{"WI-a": 3, "WI-b": "n"}'])
    def test_unreadable_state_reads_as_unread(self, tmp_path: Path, text: str) -> None:
        path = tmp_path / "read_state.json"
        path.write_text(text)
        assert load_acks(path) == ({"WI-b": "n"} if "WI-b" in text else {})

    def test_absent_state(self, tmp_path: Path) -> None:
        assert load_acks(tmp_path / "none.json") == {}

    def test_the_path_is_beside_the_tui_preferences(self, tmp_path: Path) -> None:
        from hypergumbo_tracker.tui import tui_preferences_path

        env = {"XDG_STATE_HOME": str(tmp_path / "state")}
        assert read_state_path(tmp_path, environ=env).parent == (
            tui_preferences_path(tmp_path, environ=env).parent
        )
        assert read_state_path(tmp_path, environ=env).name == "read_state.json"

    def test_current_reader(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_agent_uid: None,
    ) -> None:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        path = read_state_path(tmp_path)
        acknowledge(path, [_item(_e("human", "alice", "q", nonce="n9"))])
        from types import SimpleNamespace

        ts = SimpleNamespace(
            config=SimpleNamespace(agent_usernames=["*_agent"]),
            _tracker_root=tmp_path,
        )
        reader = current_reader(ts)  # type: ignore[arg-type]
        assert (reader.actor, reader.by) == ("test_agent", "agent")
        assert reader.acks == {"WI-t": "n9"}


def _thread(tmp_path: Path) -> Path:
    from test_cli import _add_item_with_discussion, _setup_tracker

    root = _setup_tracker(tmp_path)
    _add_item_with_discussion(
        root / "tracker" / ".ops", "WI-c",
        discussion_ops=[{"at": "2026-01-02T00:00:00Z", "by": "human",
                         "actor": "alice", "message": "question?"}],
    )
    return root


def _run(root: Path, *argv: str) -> None:
    from hypergumbo_tracker.cli import main

    with pytest.raises(SystemExit) as exc:
        main(["--tracker-root", str(root), *argv])
    assert exc.value.code == 0


class TestShowAcknowledges:
    """A person who is shown a thread has read it; an agent has read it only
    when it replies (owner ruling, 2026-12-13)."""

    def test_for_a_person(
        self, tmp_path: Path, capsys: pytest.CaptureFixture, mock_human_uid: None,
    ) -> None:
        root = _thread(tmp_path)
        _run(root, "check-messages")
        assert "WI-c" in capsys.readouterr().out
        _run(root, "show", "WI-c")
        assert load_acks(read_state_path(root)) == {"WI-c": "d000"}
        capsys.readouterr()
        _run(root, "check-messages")
        assert "WI-c" not in capsys.readouterr().out

    def test_not_for_an_agent(
        self, tmp_path: Path, capsys: pytest.CaptureFixture, mock_agent_uid: None,
    ) -> None:
        root = _thread(tmp_path)
        _run(root, "show", "WI-c")
        assert not read_state_path(root).exists()
        capsys.readouterr()
        _run(root, "check-messages")
        assert "WI-c" in capsys.readouterr().out

    def test_a_failed_save_leaves_the_thread_unread(
        self, tmp_path: Path, capsys: pytest.CaptureFixture,
        mock_human_uid: None, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from hypergumbo_tracker import cli

        def boom(*_a: object) -> None:
            raise OSError("read-only")

        monkeypatch.setattr(cli, "acknowledge", boom)
        root = _thread(tmp_path)
        _run(root, "show", "WI-c")
        assert "question?" in capsys.readouterr().out
        assert not read_state_path(root).exists()


class TestCheckMessagesContext:
    def test_prior_entries_are_those_before_the_first_unread(
        self, tmp_path: Path, capsys: pytest.CaptureFixture, mock_agent_uid: None,
    ) -> None:
        """Another agent's reply after the question is not shown as context
        before it: the cut is by position."""
        import json

        from test_cli import _add_item_with_discussion, _setup_tracker

        root = _setup_tracker(tmp_path)
        _add_item_with_discussion(
            root / "tracker" / ".ops", "WI-c",
            discussion_ops=[
                {"at": "2026-01-02T00:00:00Z", "by": "agent",
                 "actor": "test_agent", "message": "earlier"},
                {"at": "2026-01-02T01:00:00Z", "by": "human",
                 "actor": "alice", "message": "question?"},
                {"at": "2026-01-02T02:00:00Z", "by": "agent",
                 "actor": "bot", "message": "other agent"},
            ],
        )
        _run(root, "--json", "check-messages")
        out = json.loads(capsys.readouterr().out)
        assert [m["message"] for m in out[0]["unread_messages"]] == ["question?"]
        assert [m["message"] for m in out[0]["prior_discussion"]] == ["earlier"]
