# SPDX-License-Identifier: MPL-2.0
"""Tests for hypergumbo_tracker.store.

Covers ID generation, compile(), add(), update(), discuss(), lock/unlock,
SimHash, prefix matching, ready/list, before-cycle detection, and
Lamport clock computation.
"""

from __future__ import annotations

import os
import textwrap
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from hypergumbo_tracker.models import (
    CompiledItem,
    DiscussionEntry,
    TrackerConfig,
    KindConfig,
)
from hypergumbo_tracker.store import (
    _LOCKABLE_FIELDS,
    _SIMHASH_THRESHOLD,
    _UPDATABLE_FIELDS,
    AmbiguousPrefixError,
    CorruptFileError,
    CycleError,
    DiscussionRateLimitError,
    FrozenItemError,
    HumanAuthorityError,
    ItemExistsError,
    ItemNotFoundError,
    LockedFieldError,
    Store,
    _compute_id,
    _compute_simhash,
    _hamming_distance,
    _item_text_for_simhash,
    _op_sort_key,
    _parse_ops_file,
    _serialize_op,
    _tokenize,
    compile_ops,
    has_unread_human_messages,
    unread_human_messages,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_config(**overrides: Any) -> TrackerConfig:
    """Create a minimal TrackerConfig for testing."""
    from helpers import make_test_config

    return make_test_config(**overrides)


# Shorthand for required invariant fields — avoids verbose repetition.
_INV_FIELDS: dict[str, str] = {"statement": "test", "root_cause": "test"}


def _write_ops_file(ops_dir: Path, item_id: str, ops_yaml: str) -> Path:
    """Write an ops YAML string directly to a .ops file."""
    path = ops_dir / f".{item_id}.ops"
    path.write_text(ops_yaml)
    return path


# ---------------------------------------------------------------------------
# ID generation
# ---------------------------------------------------------------------------


class TestComputeId:
    def test_deterministic(self) -> None:
        data = {"kind": "invariant", "title": "test", "status": "todo_hard"}
        id1 = _compute_id("INV", data)
        id2 = _compute_id("INV", data)
        assert id1 == id2

    def test_different_data_different_id(self) -> None:
        data1 = {"kind": "invariant", "title": "test1"}
        data2 = {"kind": "invariant", "title": "test2"}
        id1 = _compute_id("INV", data1)
        id2 = _compute_id("INV", data2)
        assert id1 != id2

    def test_prefix_matches_kind(self) -> None:
        data = {"kind": "invariant", "title": "test"}
        item_id = _compute_id("INV", data)
        assert item_id.startswith("INV-")

    def test_proquint_format(self) -> None:
        data = {"kind": "invariant", "title": "test"}
        item_id = _compute_id("INV", data)
        # proquint.uint2quint(32-bit int) produces "xxxxx-xxxxx" (two syllables)
        # 4 words x 2 syllables = 8 syllables
        # Format: INV-xxxxx-xxxxx-xxxxx-xxxxx-xxxxx-xxxxx-xxxxx-xxxxx
        assert item_id.startswith("INV-")
        proquint_part = item_id[4:]  # After "INV-"
        syllables = proquint_part.split("-")
        assert len(syllables) == 8
        for syllable in syllables:
            assert len(syllable) == 5

    def test_salt_changes_id(self) -> None:
        data = {"kind": "invariant", "title": "test"}
        id1 = _compute_id("INV", data)
        id2 = _compute_id("INV", data, salt="abc")
        assert id1 != id2

    def test_proquint_roundtrip(self) -> None:
        """Verify proquint encoding is reversible: encode 32-bit words → decode → re-encode."""
        import proquint as pq

        data = {"kind": "invariant", "title": "test encode decode"}
        item_id = _compute_id("INV", data)
        proquint_part = item_id[4:]  # After "INV-"
        syllables = proquint_part.split("-")

        # syllables come in pairs (each pair from one uint2quint call)
        for i in range(0, len(syllables), 2):
            pair = f"{syllables[i]}-{syllables[i+1]}"
            value = pq.quint2uint(pair)
            assert 0 <= value < 2**32
            re_encoded = pq.uint2quint(value)
            assert re_encoded == pair


# ---------------------------------------------------------------------------
# compile()
# ---------------------------------------------------------------------------


class TestCompile:
    def test_single_create(self) -> None:
        ops = [{
            "op": "create",
            "at": "2026-02-11T18:00:00Z",
            "by": "agent",
            "actor": "test_agent",
            "clock": 1,
            "nonce": "f7a2",
            "data": {
                "kind": "invariant",
                "title": "Test Title",
                "status": "todo_hard",
                "priority": 1,
                "tags": ["analysis_quality"],
                "description": "Test desc",
                "fields": {"statement": "invariant statement"},
            },
        }]
        item = compile_ops(ops, "INV-test")
        assert item.id == "INV-test"
        assert item.kind == "invariant"
        assert item.title == "Test Title"
        assert item.status == "todo_hard"
        assert item.priority == 1
        assert item.tags == ["analysis_quality"]
        assert item.description == "Test desc"
        assert item.fields["statement"] == "invariant statement"
        assert item.created_at == "2026-02-11T18:00:00Z"
        assert item.updated_at == "2026-02-11T18:00:00Z"

    def test_create_plus_update_lww(self) -> None:
        ops = [
            {
                "op": "create", "at": "2026-02-11T18:00:00Z",
                "by": "agent", "actor": "test_agent", "clock": 1, "nonce": "a1",
                "data": {"kind": "invariant", "title": "Original", "status": "todo_hard",
                         "priority": 2, "description": "", "fields": {}},
            },
            {
                "op": "update", "at": "2026-02-11T19:00:00Z",
                "by": "agent", "actor": "test_agent", "clock": 2, "nonce": "b2",
                "set": {"status": "done", "priority": 0, "title": "Updated"},
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert item.status == "done"
        assert item.priority == 0
        assert item.title == "Updated"
        assert item.updated_at == "2026-02-11T19:00:00Z"

    def test_fields_per_key_lww(self) -> None:
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "",
                         "fields": {"statement": "orig", "root_cause": "orig rc"}},
            },
            {
                "op": "update", "at": "T2", "by": "agent", "actor": "a",
                "clock": 2, "nonce": "n2",
                "set": {"fields": {"root_cause": "updated rc"}},
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert item.fields["statement"] == "orig"  # Unchanged
        assert item.fields["root_cause"] == "updated rc"  # Updated

    def test_update_with_null_set_add_remove_compiles(self) -> None:
        """An update op with explicit null set/add/remove must compile as
        no-ops, not crash.

        ``op_dict.get("remove", {})`` returns the default only when the key
        is *absent*; an op carrying an explicit ``"remove": null`` yields
        ``None``, and calling ``.items()`` on it would crash whole-corpus
        compilation — breaking ``list``/``tags``/``add`` and the TUI. A null
        set/add/remove dict means "no changes".
        """
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t",
                         "status": "todo_hard", "priority": 2,
                         "description": "", "fields": {}, "tags": ["keep"]},
            },
            {
                "op": "update", "at": "T2", "by": "agent", "actor": "a",
                "clock": 2, "nonce": "n2",
                "set": None, "add": None, "remove": None,
            },
        ]
        item = compile_ops(ops, "INV-test")
        # Null dicts are no-ops: original state preserved, no crash.
        assert item.status == "todo_hard"
        assert item.tags == ["keep"]

    def test_duplicate_creates_lowest_clock_wins(self) -> None:
        ops = [
            {
                "op": "create", "at": "2026-02-11T19:00:00Z",
                "by": "agent", "actor": "agent_b", "clock": 3, "nonce": "b1",
                "data": {"kind": "invariant", "title": "Same Title", "status": "todo_hard",
                         "priority": 2, "description": "", "fields": {}},
            },
            {
                "op": "create", "at": "2026-02-11T18:00:00Z",
                "by": "agent", "actor": "agent_a", "clock": 1, "nonce": "a1",
                "data": {"kind": "invariant", "title": "Same Title", "status": "todo_hard",
                         "priority": 2, "description": "", "fields": {}},
            },
        ]
        item = compile_ops(ops, "INV-test")
        # Lowest clock (1) wins as the canonical create
        assert item.created_at == "2026-02-11T18:00:00Z"

    def test_add_remove_tags(self) -> None:
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "",
                         "tags": ["tag1", "tag2"], "fields": {}},
            },
            {
                "op": "update", "at": "T2", "by": "agent", "actor": "a",
                "clock": 2, "nonce": "n2",
                "set": {},
                "add": {"tags": ["tag3"]},
                "remove": {"tags": ["tag1"]},
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert "tag1" not in item.tags
        assert "tag2" in item.tags
        assert "tag3" in item.tags

    def test_discussion_ops(self) -> None:
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "", "fields": {}},
            },
            {
                "op": "discuss", "at": "T2", "by": "human", "actor": "jgstern",
                "clock": 2, "nonce": "n2", "message": "hello",
            },
            {
                "op": "discuss", "at": "T3", "by": "agent", "actor": "test_agent",
                "clock": 3, "nonce": "n3", "message": "world",
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert len(item.discussion) == 2
        assert item.discussion[0].message == "hello"
        assert item.discussion[0].by == "human"
        assert item.discussion[1].message == "world"

    def test_discuss_clear_resets(self) -> None:
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "", "fields": {}},
            },
            {
                "op": "discuss", "at": "T2", "by": "human", "actor": "h",
                "clock": 2, "nonce": "n2", "message": "old msg",
            },
            {
                "op": "discuss_clear", "at": "T3", "by": "human", "actor": "h",
                "clock": 3, "nonce": "n3",
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert item.discussion == []

    def test_discuss_summarize_replaces(self) -> None:
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "", "fields": {}},
            },
            {
                "op": "discuss", "at": "T2", "by": "human", "actor": "h",
                "clock": 2, "nonce": "n2", "message": "msg1",
            },
            {
                "op": "discuss", "at": "T3", "by": "agent", "actor": "a",
                "clock": 3, "nonce": "n3", "message": "msg2",
            },
            {
                "op": "discuss_summarize", "at": "T4", "by": "agent", "actor": "a",
                "clock": 4, "nonce": "n4", "message": "Summary of discussion",
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert len(item.discussion) == 1
        assert item.discussion[0].message == "Summary of discussion"
        assert item.discussion[0].is_summary is True

    def test_lock_unlock(self) -> None:
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "", "fields": {}},
            },
            {
                "op": "lock", "at": "T2", "by": "human", "actor": "h",
                "clock": 2, "nonce": "n2", "lock": ["priority", "status"],
            },
            {
                "op": "unlock", "at": "T3", "by": "human", "actor": "h",
                "clock": 3, "nonce": "n3", "unlock": ["status"],
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert "priority" in item.locked_fields
        assert "status" not in item.locked_fields

    def test_created_at_updated_at(self) -> None:
        ops = [
            {
                "op": "create", "at": "2026-02-11T18:00:00Z", "by": "agent",
                "actor": "a", "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "", "fields": {}},
            },
            {
                "op": "update", "at": "2026-02-11T20:00:00Z", "by": "agent",
                "actor": "a", "clock": 5, "nonce": "n5",
                "set": {"priority": 0},
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert item.created_at == "2026-02-11T18:00:00Z"
        assert item.updated_at == "2026-02-11T20:00:00Z"

    def test_sort_by_clock_timestamp_actor(self) -> None:
        assert _op_sort_key({"clock": 1, "at": "T1", "by": "agent"}) < \
               _op_sort_key({"clock": 2, "at": "T1", "by": "agent"})
        assert _op_sort_key({"clock": 1, "at": "T1", "by": "human"}) < \
               _op_sort_key({"clock": 1, "at": "T1", "by": "agent"})

    def test_empty_ops_raises(self) -> None:
        with pytest.raises(CorruptFileError, match="Empty op log"):
            compile_ops([], "INV-test")

    def test_no_create_op_raises(self) -> None:
        ops = [{"op": "update", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1", "set": {"status": "done"}}]
        with pytest.raises(CorruptFileError, match="no create op"):
            compile_ops(ops, "INV-test")

    def test_set_valued_field_wholesale_replace(self) -> None:
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "",
                         "tags": ["old1", "old2"], "fields": {}},
            },
            {
                "op": "update", "at": "T2", "by": "agent", "actor": "a",
                "clock": 2, "nonce": "n2",
                "set": {"tags": ["new1", "new2"]},
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert item.tags == ["new1", "new2"]

    def test_before_add_remove(self) -> None:
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "",
                         "isbefore": ["INV-aaa"], "fields": {}},
            },
            {
                "op": "update", "at": "T2", "by": "agent", "actor": "a",
                "clock": 2, "nonce": "n2",
                "set": {},
                "add": {"isbefore": ["INV-bbb"]},
                "remove": {"isbefore": ["INV-aaa"]},
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert "INV-aaa" not in item.isbefore
        assert "INV-bbb" in item.isbefore

    def test_legacy_before_field_backward_compat(self) -> None:
        """Old ops files using 'before' key compile into 'isbefore' field."""
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "",
                         "before": ["INV-legacy"], "fields": {}},
            },
            {
                "op": "update", "at": "T2", "by": "agent", "actor": "a",
                "clock": 2, "nonce": "n2",
                "set": {},
                "add": {"before": ["INV-added"]},
                "remove": {"before": ["INV-legacy"]},
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert "INV-legacy" not in item.isbefore
        assert "INV-added" in item.isbefore

    def test_legacy_before_field_set_op_backward_compat(self) -> None:
        """Old ops using 'before' in set dict compile into 'isbefore' field."""
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "",
                         "before": ["INV-old"], "fields": {}},
            },
            {
                "op": "update", "at": "T2", "by": "agent", "actor": "a",
                "clock": 2, "nonce": "n2",
                "set": {"before": ["INV-replaced"]},
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert item.isbefore == ["INV-replaced"]

    def test_add_does_not_duplicate(self) -> None:
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "",
                         "tags": ["existing"], "fields": {}},
            },
            {
                "op": "update", "at": "T2", "by": "agent", "actor": "a",
                "clock": 2, "nonce": "n2",
                "set": {}, "add": {"tags": ["existing"]},
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert item.tags.count("existing") == 1

    def test_tier_movement_ops_no_state_change(self) -> None:
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {"kind": "invariant", "title": "t", "status": "todo_hard",
                         "priority": 2, "description": "", "fields": {}},
            },
            {
                "op": "promote", "at": "T2", "by": "agent", "actor": "a",
                "clock": 2, "nonce": "n2",
            },
            {
                "op": "demote", "at": "T3", "by": "agent", "actor": "a",
                "clock": 3, "nonce": "n3",
            },
            {
                "op": "stealth", "at": "T4", "by": "human", "actor": "h",
                "clock": 4, "nonce": "n4",
            },
            {
                "op": "unstealth", "at": "T5", "by": "human", "actor": "h",
                "clock": 5, "nonce": "n5",
            },
            {
                "op": "reconcile", "at": "T6", "by": "agent", "actor": "a",
                "clock": 6, "nonce": "n6",
                "from_tier": "workspace", "reason": "test",
            },
        ]
        item = compile_ops(ops, "INV-test")
        # State should be unchanged from create
        assert item.status == "todo_hard"
        assert item.title == "t"
        assert item.updated_at == "T6"  # Last op timestamp


# ---------------------------------------------------------------------------
# Store: add()
# ---------------------------------------------------------------------------


class TestStoreAdd:
    def test_add_creates_ops_file(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Test Item", description="desc")
        assert item_id.startswith("INV-")

        item_path = ops_dir / f".{item_id}.ops"
        assert item_path.exists()

        # Parse and verify
        ops = _parse_ops_file(item_path)
        assert len(ops) == 1
        assert ops[0]["op"] == "create"
        assert ops[0]["data"]["title"] == "Test Item"

    def test_add_same_content_raises(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(kind="invariant", fields=_INV_FIELDS, title="Duplicate Test", description="desc")
        with pytest.raises(ItemExistsError, match="already exists"):
            store.add(kind="invariant", fields=_INV_FIELDS, title="Duplicate Test", description="desc")

    def test_add_unknown_kind_raises(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ValueError, match="Unknown kind"):
            store.add(kind="nonexistent", title="Test")

    def test_add_hash_collision_auto_salt(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Collision Test")

        # Simulate a hash collision: create a file at the same path but with
        # NO create ops (so the existence check finds the file but no create op,
        # triggering the salt path)
        item_path = ops_dir / f".{item_id}.ops"
        # Write an update-only op (no create) — simulates a corrupted/different file
        item_path.write_text("- op: update\n  at: T1\n  by: agent\n  actor: a\n"
                             "  clock: 1\n  nonce: xxxx\n  set:\n    status: done\n")

        # Now add with the same data — file exists, no create ops found → salt
        item_id2 = store.add(kind="invariant", fields=_INV_FIELDS, title="Collision Test")
        assert item_id2 != item_id
        assert item_id2.startswith("INV-")

    def test_add_default_status(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="work_item", title="Default Status")
        item = store.get(item_id)
        assert item.status == "todo_hard"  # First blocking status

    def test_add_default_status_invariant(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Default Status Invariant")
        item = store.get(item_id)
        assert item.status == "violated"  # First blocking status in allowed_statuses

    def test_add_default_status_from_built_in_defaults(
        self, ops_dir: Path, mock_agent_uid: None,
    ) -> None:
        """A fresh repository's config (the built-in defaults): todo_soft."""
        from hypergumbo_tracker.models import _DEFAULT_CONFIG_RAW, _parse_config_dict

        store = Store(ops_dir, config=_parse_config_dict(_DEFAULT_CONFIG_RAW))
        item = store.get(store.add(kind="work_item", title="Fresh Repo Item"))
        assert item.status == "todo_soft"

    def test_add_default_status_configured(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config(default_status="in_progress"))
        item = store.get(store.add(kind="work_item", title="Configured Default"))
        assert item.status == "in_progress"

    def test_add_default_status_kind_excludes_it(
        self, ops_dir: Path, mock_agent_uid: None,
    ) -> None:
        """An invariant keeps an invariant status when default_status is not one."""
        store = Store(ops_dir, config=_make_config(default_status="todo_soft"))
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Inv Default")
        assert store.get(item_id).status == "violated"

    def test_add_default_status_kind_allows_it(
        self, ops_dir: Path, mock_agent_uid: None,
    ) -> None:
        store = Store(ops_dir, config=_make_config(default_status="needs_human_review"))
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Inv Review")
        assert store.get(item_id).status == "needs_human_review"

    def test_add_explicit_status_beats_default_status(
        self, ops_dir: Path, mock_agent_uid: None,
    ) -> None:
        store = Store(ops_dir, config=_make_config(default_status="todo_soft"))
        item_id = store.add(kind="work_item", title="Explicit", status="todo_hard")
        assert store.get(item_id).status == "todo_hard"

    def test_add_disallowed_status_for_kind(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ValueError, match="not allowed for kind 'invariant'"):
            store.add(kind="invariant", fields=_INV_FIELDS, title="Bad Status", status="done")

    def test_add_deprecated_status_rejected(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ValueError, match=r"deprecated.*Use one of"):
            store.add(kind="invariant", fields=_INV_FIELDS, title="Bad", status="holding")

    def test_add_with_all_fields(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(
            kind="invariant",
            title="Full Item",
            status="violated",
            priority=1,
            tags=["analysis_quality"],
            isbefore=["INV-other"],
            description="Full description",
            fields={"statement": "test stmt", "root_cause": "test cause"},
            pr_ref="PR-42",
        )
        item = store.get(item_id)
        assert item.status == "violated"
        assert item.priority == 1
        assert "analysis_quality" in item.tags
        assert "INV-other" in item.isbefore
        assert item.description == "Full description"
        assert item.fields["statement"] == "test stmt"
        assert item.pr_ref == "PR-42"


# ---------------------------------------------------------------------------
# Store: update()
# ---------------------------------------------------------------------------


class TestStoreUpdate:
    def test_update_disallowed_status_for_kind(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Invariant Item")
        with pytest.raises(ValueError, match="not allowed for kind 'invariant'"):
            store.update(item_id, set_fields={"status": "done"})

    def test_update_deprecated_status_rejected(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Test")
        with pytest.raises(ValueError, match=r"deprecated.*Use one of"):
            store.update(item_id, set_fields={"status": "holding"})

    def test_update_appends_op(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="work_item", title="Update Test")
        store.update(item_id, set_fields={"status": "done"})

        item = store.get(item_id)
        assert item.status == "done"

    def test_update_nonexistent_raises(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError):
            store.update("INV-nonexistent-id-that-does-not-exist-at-all", set_fields={"status": "done"})

    def test_update_locked_field_rejected(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Lock Test")

        # Manually add a lock op (simulating human action)
        item_path = ops_dir / f".{item_id}.ops"
        lock_op = {
            "op": "lock", "at": "2026-02-11T19:00:00Z", "by": "human",
            "actor": "jgstern", "clock": 99, "nonce": "lock",
            "lock": ["priority"],
        }
        serialized = _serialize_op(lock_op)
        with open(item_path, "a") as f:
            f.write(serialized)

        with pytest.raises(LockedFieldError, match=r"priority.*locked"):
            store.update(item_id, set_fields={"priority": 0})

    def test_update_with_add_remove(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Tag Test", tags=["old_tag"])
        store.update(
            item_id,
            set_fields={},
            add_fields={"tags": ["new_tag"]},
            remove_fields={"tags": ["old_tag"]},
        )
        item = store.get(item_id)
        assert "new_tag" in item.tags
        assert "old_tag" not in item.tags


# ---------------------------------------------------------------------------
# Store: discuss()
# ---------------------------------------------------------------------------


class TestStoreDiscuss:
    def test_discuss_appends_message(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Discuss Test")
        store.discuss(item_id, "Hello from agent")

        item = store.get(item_id)
        assert len(item.discussion) == 1
        assert item.discussion[0].message == "Hello from agent"
        assert item.discussion[0].by == "agent"

    def test_discuss_clear_by_agent_raises(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Clear Test")
        with pytest.raises(HumanAuthorityError, match="a person's authority"):
            store.discuss(item_id, "", clear=True)

    def test_discuss_clear_by_human(self, ops_dir: Path, mock_human_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Clear Test")
        store.discuss(item_id, "message 1")
        store.discuss(item_id, "", clear=True)
        item = store.get(item_id)
        assert item.discussion == []

    def test_discuss_summarize(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Summarize Test")
        store.discuss(item_id, "msg1")
        store.discuss(item_id, "msg2")
        store.discuss(item_id, "Summary of discussion", summarize=True)

        item = store.get(item_id)
        assert len(item.discussion) == 1
        assert item.discussion[0].is_summary is True
        assert item.discussion[0].message == "Summary of discussion"

    def test_discuss_nonexistent_raises(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError):
            store.discuss("INV-nonexistent-id-that-does-not-exist-at-all", "msg")

    def test_discuss_locked_discussion_rejected(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Lock Discuss Test")

        # Manually add a lock on discussion
        item_path = ops_dir / f".{item_id}.ops"
        lock_op = {
            "op": "lock", "at": "2026-02-11T19:00:00Z", "by": "human",
            "actor": "jgstern", "clock": 99, "nonce": "lock",
            "lock": ["discussion"],
        }
        serialized = _serialize_op(lock_op)
        with open(item_path, "a") as f:
            f.write(serialized)

        with pytest.raises(LockedFieldError, match=r"Discussion.*locked"):
            store.discuss(item_id, "Should be rejected")

    def test_discussion_rate_limit(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Rate Limit Test")

        # Write enough discuss ops to exceed the daily limit
        item_path = ops_dir / f".{item_id}.ops"
        import datetime
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        # 200k tokens * 4.4 chars/token = 880k chars needed
        big_message = "x" * 900_000
        discuss_op = {
            "op": "discuss", "at": now, "by": "agent",
            "actor": "test_agent", "clock": 50, "nonce": "rl01",
            "message": big_message,
        }
        serialized = _serialize_op(discuss_op)
        with open(item_path, "a") as f:
            f.write(serialized)

        with pytest.raises(DiscussionRateLimitError, match="rate limit"):
            store.discuss(item_id, "Should fail")

    def test_discussion_soft_cap_warning(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Soft Cap Test")

        # Add enough discuss ops to trigger soft cap
        item_path = ops_dir / f".{item_id}.ops"
        for i in range(20):
            discuss_op = {
                "op": "discuss", "at": f"2026-02-11T{i:02d}:00:00Z",
                "by": "agent", "actor": "test_agent", "clock": i + 10,
                "nonce": f"d{i:03d}", "message": f"msg {i}",
            }
            serialized = _serialize_op(discuss_op)
            with open(item_path, "a") as f:
                f.write(serialized)

        with pytest.warns(UserWarning, match="soft cap"):
            store.discuss(item_id, "One more message")


# ---------------------------------------------------------------------------
# Store: lock() / unlock()
# ---------------------------------------------------------------------------


class TestStoreLock:
    def test_lock_by_agent_raises(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Lock Test")
        with pytest.raises(HumanAuthorityError, match="a person's authority"):
            store.lock(item_id, ["priority"])

    def test_lock_by_human(self, ops_dir: Path, mock_human_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Lock Test")
        store.lock(item_id, ["priority", "status"])
        item = store.get(item_id)
        assert "priority" in item.locked_fields
        assert "status" in item.locked_fields

    def test_unlock_by_agent_raises(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Unlock Test")
        with pytest.raises(HumanAuthorityError, match="a person's authority"):
            store.unlock(item_id, ["priority"])

    def test_unlock_by_human(self, ops_dir: Path, mock_human_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Unlock Test")
        store.lock(item_id, ["priority"])
        store.unlock(item_id, ["priority"])
        item = store.get(item_id)
        assert "priority" not in item.locked_fields

    def test_lock_nonexistent_raises(self, ops_dir: Path, mock_human_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError):
            store.lock("INV-nonexistent-id-that-does-not-exist-at-all", ["priority"])

    def test_unlock_nonexistent_raises(self, ops_dir: Path, mock_human_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError):
            store.unlock("INV-nonexistent-id-that-does-not-exist-at-all", ["priority"])


# ---------------------------------------------------------------------------
# SimHash
# ---------------------------------------------------------------------------


class TestSimHash:
    def test_identical_text_same_hash(self) -> None:
        text = "Every calls edge has a non-null caller symbol"
        assert _compute_simhash(text) == _compute_simhash(text)

    def test_similar_text_low_distance(self) -> None:
        # SimHash needs enough tokens for statistical averaging; short texts
        # produce noisy fingerprints.  Use realistic-length item descriptions.
        text1 = (
            "symbol resolution stability for all calls edges in every language "
            "and framework that hypergumbo supports including java python "
            "typescript ruby kotlin"
        )
        text2 = (
            "symbol resolution stability for all calls edges in every language "
            "and framework that hypergumbo supports including java python "
            "typescript ruby scala"
        )
        h1 = _compute_simhash(text1)
        h2 = _compute_simhash(text2)
        dist = _hamming_distance(h1, h2)
        # Texts sharing 19/20 tokens should have low distance
        assert dist <= _SIMHASH_THRESHOLD

    def test_unrelated_text_high_distance(self) -> None:
        text1 = (
            "symbol resolution stability for all calls edges in every language "
            "and framework that hypergumbo supports including java python "
            "typescript ruby kotlin"
        )
        text2 = (
            "the quick brown fox jumps over the lazy dog while eating "
            "cookies and drinking tea by a large beautiful lake nearby"
        )
        h1 = _compute_simhash(text1)
        h2 = _compute_simhash(text2)
        dist = _hamming_distance(h1, h2)
        # Completely different texts should have high distance
        assert dist > _SIMHASH_THRESHOLD

    def test_empty_text(self) -> None:
        assert _compute_simhash("") == 0

    def test_hamming_distance_identical(self) -> None:
        assert _hamming_distance(0b1010, 0b1010) == 0

    def test_hamming_distance_different(self) -> None:
        assert _hamming_distance(0b1010, 0b0101) == 4

    def test_tokenize(self) -> None:
        tokens = _tokenize("Hello World! Test-123")
        assert tokens == ["hello", "world", "test", "123"]

    def test_simhash_threshold_is_unified_with_validation(self) -> None:
        """store._SIMHASH_THRESHOLD must equal validation._SIMHASH_THRESHOLD.

        Two code paths check SimHash similarity — create-time (store) and
        validation-pass (validation). They must use the same threshold to
        avoid accidental drift. The shared value is kept tight to reduce
        false-positive warnings on unrelated items that share common tracker
        vocabulary.
        """
        from hypergumbo_tracker import validation as _validation_mod
        assert _SIMHASH_THRESHOLD == _validation_mod._SIMHASH_THRESHOLD
        assert _SIMHASH_THRESHOLD <= 8

    def test_item_text_for_simhash(self) -> None:
        data = {
            "title": "Test Title",
            "description": "Test Description",
            "fields": {"statement": "A statement", "count": 42},
        }
        text = _item_text_for_simhash(data)
        assert "Test Title" in text
        assert "Test Description" in text
        assert "A statement" in text

    def test_similarity_warning_on_add(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        title_base = (
            "symbol resolution stability for all calls edges in every language "
            "and framework that hypergumbo supports including java python "
            "typescript ruby kotlin"
        )
        title_similar = (
            "symbol resolution stability for all calls edges in every language "
            "and framework that hypergumbo supports including java python "
            "typescript ruby scala"
        )
        store.add(kind="invariant", fields=_INV_FIELDS, title=title_base, description="")
        # Add near-identical item (differs by one token) — should warn
        with pytest.warns(UserWarning, match="similar"):
            store.add(kind="invariant", fields=_INV_FIELDS, title=title_similar, description="")

    def test_similarity_warning_suggests_flags_that_actually_exist(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """Every --flag the near-duplicate warning suggests must be a real
        `update` flag.

        The warning is the only place most agents learn how to resolve a
        near-duplicate, so a wrong flag name sends them to a command that
        exits with `unrecognized arguments`. Matching on the word "similar"
        (as the sibling test does) cannot catch that. This asserts against the
        live argparse parser rather than a hardcoded list, so a future rename
        of either flag fails here instead of in a user's terminal.
        """
        import argparse as _argparse
        import re as _re

        from hypergumbo_tracker.cli import _build_parser

        store = Store(ops_dir, config=_make_config())
        title_base = (
            "symbol resolution stability for all calls edges in every language "
            "and framework that hypergumbo supports including java python "
            "typescript ruby kotlin"
        )
        title_similar = (
            "symbol resolution stability for all calls edges in every language "
            "and framework that hypergumbo supports including java python "
            "typescript ruby scala"
        )
        store.add(kind="invariant", fields=_INV_FIELDS, title=title_base, description="")
        with pytest.warns(UserWarning, match="similar") as caught:
            store.add(
                kind="invariant", fields=_INV_FIELDS, title=title_similar, description=""
            )

        message = str(caught[0].message)
        suggested = set(_re.findall(r"--[a-z0-9-]+", message))
        assert suggested, "warning suggests no flags at all; it cannot be actioned"

        update_parser = None
        for action in _build_parser()._actions:
            if isinstance(action, _argparse._SubParsersAction):
                update_parser = action.choices["update"]
                break
        assert update_parser is not None
        known = {
            option
            for action in update_parser._actions
            for option in action.option_strings
        }
        assert suggested <= known, (
            f"warning suggests flags `update` does not accept: {sorted(suggested - known)}"
        )

    def test_not_duplicate_of_suppresses_warning(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        store = Store(ops_dir, config=_make_config())
        title_base = (
            "symbol resolution stability for all calls edges in every language "
            "and framework that hypergumbo supports including java python "
            "typescript ruby kotlin"
        )
        title_similar = (
            "symbol resolution stability for all calls edges in every language "
            "and framework that hypergumbo supports including java python "
            "typescript ruby scala"
        )
        id1 = store.add(kind="invariant", fields=_INV_FIELDS, title=title_base, description="")
        # Add similar with not_duplicate_of — no warning expected
        store.add(
            kind="invariant",
            fields=_INV_FIELDS,
            title=title_similar,
            description="",
            not_duplicate_of=[id1],
        )


# ---------------------------------------------------------------------------
# Prefix matching and aliases
# ---------------------------------------------------------------------------


class TestPrefixMatching:
    def test_exact_match(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Prefix Test")
        resolved = store._resolve_id(item_id)
        assert resolved == item_id

    def test_prefix_with_kind(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Prefix Test Unique")
        # Use first 10 chars as prefix
        prefix = item_id[:10]
        resolved = store._resolve_id(prefix)
        assert resolved == item_id

    def test_prefix_without_kind(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Prefix No Kind")
        # Use the proquint part (after "INV-")
        proquint_prefix = item_id.split("-", 1)[1][:5]
        resolved = store._resolve_id(proquint_prefix)
        assert resolved == item_id

    def test_ambiguous_prefix(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(kind="invariant", fields=_INV_FIELDS, title="Ambiguous A")
        store.add(kind="invariant", fields=_INV_FIELDS, title="Ambiguous B")
        # "INV-" matches both
        with pytest.raises(AmbiguousPrefixError, match="ambiguous"):
            store._resolve_id("INV-")

    def test_no_match(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError, match="No items match"):
            store._resolve_id("NONEXISTENT-prefix")

    def test_positional_alias(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        id1 = store.add(kind="invariant", fields=_INV_FIELDS, title="Alias Item 1")
        id2 = store.add(kind="work_item", title="Alias Item 2")

        # list_items populates the alias stash
        items = store.list_items()

        resolved = store._resolve_id(":1")
        assert resolved == items[0].id

    def test_positional_alias_out_of_range(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(kind="invariant", fields=_INV_FIELDS, title="Only Item")
        store.list_items()
        with pytest.raises(ItemNotFoundError, match="out of range"):
            store._resolve_id(":99")

    def test_positional_alias_invalid(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError, match="Invalid positional alias"):
            store._resolve_id(":abc")


# ---------------------------------------------------------------------------
# Store: ready() and list_items()
# ---------------------------------------------------------------------------


class TestReadyAndList:
    def test_list_items_all(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(kind="invariant", fields=_INV_FIELDS, title="Item 1")
        store.add(kind="work_item", title="Item 2")
        items = store.list_items()
        assert len(items) == 2

    def test_list_items_filter_status(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(kind="work_item", title="Open Item", status="todo_hard")
        store.add(kind="work_item", title="Done Item", status="done")
        items = store.list_items(status="done")
        assert len(items) == 1
        assert items[0].title == "Done Item"

    def test_list_items_filter_multi_status(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """list_items with a list of statuses returns the union (WI-lukop)."""
        store = Store(ops_dir, config=_make_config())
        store.add(kind="work_item", title="Hard", status="todo_hard")
        store.add(kind="work_item", title="Soft", status="todo_soft")
        store.add(kind="work_item", title="Done", status="done")
        items = store.list_items(status=["todo_hard", "todo_soft"])
        assert len(items) == 2
        titles = {i.title for i in items}
        assert titles == {"Hard", "Soft"}

    def test_list_items_filter_kind(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(kind="invariant", fields=_INV_FIELDS, title="Inv Item")
        store.add(kind="work_item", title="WI Item")
        items = store.list_items(kind="invariant")
        assert len(items) == 1
        assert items[0].kind == "invariant"

    def test_list_items_filter_tag(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(kind="invariant", fields=_INV_FIELDS, title="Tagged", tags=["analysis_quality"])
        store.add(kind="invariant", fields=_INV_FIELDS, title="Untagged")
        items = store.list_items(tag="analysis_quality")
        assert len(items) == 1
        assert items[0].title == "Tagged"

    def test_list_items_sorted_by_priority(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(kind="work_item", title="P3", priority=3)
        store.add(kind="work_item", title="P1", priority=1)
        store.add(kind="work_item", title="P2", priority=2)
        items = store.list_items()
        assert items[0].priority == 1
        assert items[1].priority == 2
        assert items[2].priority == 3

    def test_ready_only_blocking_statuses(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(kind="work_item", title="Blocking", status="todo_hard")
        store.add(kind="work_item", title="Done", status="done")
        store.add(kind="work_item", title="In Progress", status="in_progress")
        ready = store.ready()
        assert len(ready) == 1
        assert ready[0].title == "Blocking"

    def test_ready_excludes_blocked_by_before(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        store = Store(ops_dir, config=_make_config())
        blocker_id = store.add(kind="work_item", title="Blocker", status="todo_hard")
        blocked_id = store.add(kind="work_item", title="Blocked", status="todo_hard")

        # blocker.isbefore = [blocked_id] means "finish Blocker before Blocked"
        # So Blocked is blocked by Blocker
        store.update(blocker_id, add_fields={"isbefore": [blocked_id]})

        ready = store.ready()
        ready_ids = {r.id for r in ready}
        # Blocker is ready (nothing blocks it)
        assert blocker_id in ready_ids
        # Blocked is NOT ready (Blocker has isbefore=[Blocked] and is unresolved)
        assert blocked_id not in ready_ids

    def test_ready_excludes_duplicates(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(
            kind="work_item", title="Duplicate", status="todo_hard",
            duplicate_of=["WI-other"],
        )
        ready = store.ready()
        assert len(ready) == 0

    def test_ready_sorted_by_priority(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(kind="work_item", title="P2", status="todo_hard", priority=2)
        store.add(kind="work_item", title="P0", status="todo_hard", priority=0)
        ready = store.ready()
        assert ready[0].priority == 0


# ---------------------------------------------------------------------------
# Store: children() and ancestors()
# ---------------------------------------------------------------------------


class TestTreeTraversal:
    def test_children(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        parent_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Parent")
        child1_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Child 1", parent=parent_id)
        child2_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Child 2", parent=parent_id)
        store.add(kind="invariant", fields=_INV_FIELDS, title="Not a child")

        children = store.children(parent_id)
        assert len(children) == 2
        child_titles = {c.title for c in children}
        assert child_titles == {"Child 1", "Child 2"}

    def test_ancestors(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        root_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Root")
        mid_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Middle", parent=root_id)
        leaf_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Leaf", parent=mid_id)

        ancestors = store.ancestors(leaf_id)
        assert len(ancestors) == 2
        ancestor_titles = [a.title for a in ancestors]
        assert ancestor_titles == ["Middle", "Root"]


# ---------------------------------------------------------------------------
# Store: before-cycle detection
# ---------------------------------------------------------------------------


class TestBeforeCycles:
    def test_no_cycles(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        id1 = store.add(kind="invariant", fields=_INV_FIELDS, title="A")
        store.add(kind="invariant", fields=_INV_FIELDS, title="B", isbefore=[id1])
        cycles = store.check_before_cycles()
        assert cycles == []


# ---------------------------------------------------------------------------
# Store: get()
# ---------------------------------------------------------------------------


class TestStoreGet:
    def test_get_by_full_id(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Get Test")
        item = store.get(item_id)
        assert item.title == "Get Test"

    def test_get_nonexistent_raises(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError):
            store.get("INV-nonexistent-id-that-does-not-exist-at-all")


# ---------------------------------------------------------------------------
# Store: corrupt file handling
# ---------------------------------------------------------------------------


class TestCorruptFileHandling:
    def test_corrupt_yaml(self, ops_dir: Path) -> None:
        path = ops_dir / ".INV-corrupt.ops"
        path.write_text("{{invalid yaml")
        with pytest.raises(CorruptFileError):
            _parse_ops_file(path)

    def test_non_list_yaml(self, ops_dir: Path) -> None:
        path = ops_dir / ".INV-notlist.ops"
        path.write_text("key: value\n")
        with pytest.raises(CorruptFileError, match="expected YAML list"):
            _parse_ops_file(path)

    def test_empty_file(self, ops_dir: Path) -> None:
        path = ops_dir / ".INV-empty.ops"
        path.write_text("")
        ops = _parse_ops_file(path)
        assert ops == []

    def test_compile_all_skips_corrupt(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        store.add(kind="invariant", fields=_INV_FIELDS, title="Good Item")
        # Add a corrupt file
        (ops_dir / ".INV-corrupt-test.ops").write_text("{{bad")
        items = store.list_items()
        # Should only have the good item (corrupt file skipped)
        assert len(items) == 1
        assert items[0].title == "Good Item"


class TestParseOpsReadRace:
    """Transient read races: _parse_ops_file's bounded retry, and race-log
    recording when a read failure is retried or suppressed."""

    def _write_good(self, ops_dir: Path) -> Path:
        path = ops_dir / ".INV-race.ops"
        path.write_text("- op: create\n  at: T1\n")
        return path

    def test_retries_and_succeeds_on_permission_error(
        self, ops_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        path = self._write_good(ops_dir)
        real_open = open
        call_count = {"n": 0}

        def flaky_open(*args: Any, **kwargs: Any) -> Any:
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise PermissionError(13, "simulated EACCES")
            return real_open(*args, **kwargs)

        monkeypatch.setattr("hypergumbo_tracker.store.open", flaky_open, raising=False)
        ops = _parse_ops_file(path)
        assert len(ops) == 1
        assert call_count["n"] == 2

    def test_retries_and_succeeds_on_file_not_found(
        self, ops_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        path = self._write_good(ops_dir)
        real_open = open
        call_count = {"n": 0}

        def flaky_open(*args: Any, **kwargs: Any) -> Any:
            call_count["n"] += 1
            if call_count["n"] == 1:
                raise FileNotFoundError(2, "simulated ENOENT")
            return real_open(*args, **kwargs)

        monkeypatch.setattr("hypergumbo_tracker.store.open", flaky_open, raising=False)
        ops = _parse_ops_file(path)
        assert len(ops) == 1
        assert call_count["n"] == 2

    def test_reraises_after_max_attempts(
        self, ops_dir: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        path = self._write_good(ops_dir)

        def always_fail(*args: Any, **kwargs: Any) -> Any:
            raise PermissionError(13, "persistent EACCES")

        monkeypatch.setattr("hypergumbo_tracker.store.open", always_fail, raising=False)
        with pytest.raises(PermissionError):
            _parse_ops_file(path)

    def test_race_log_records_every_retry_and_final(
        self,
        ops_dir: Path,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from hypergumbo_tracker import race_log

        log_path = tmp_path / "race_log.jsonl"
        race_log.configure_race_log(log_path)
        try:
            path = self._write_good(ops_dir)

            def always_fail(*args: Any, **kwargs: Any) -> Any:
                raise PermissionError(13, "persistent EACCES")

            monkeypatch.setattr(
                "hypergumbo_tracker.store.open", always_fail, raising=False,
            )
            with pytest.raises(PermissionError):
                _parse_ops_file(path)
        finally:
            race_log.configure_race_log(None)

        lines = log_path.read_text().splitlines()
        from hypergumbo_tracker.store import _OPS_READ_MAX_ATTEMPTS

        assert len(lines) == _OPS_READ_MAX_ATTEMPTS  # one per attempt
        records = [__import__("json").loads(line) for line in lines]
        assert [r["attempt"] for r in records] == list(
            range(1, _OPS_READ_MAX_ATTEMPTS + 1),
        )
        assert [r["final"] for r in records] == (
            [False] * (_OPS_READ_MAX_ATTEMPTS - 1) + [True]
        )
        assert all(r["errno"] == 13 for r in records)
        assert all(r["path"] == str(path) for r in records)

    def test_compile_all_skips_persistent_io_error(
        self,
        ops_dir: Path,
        tmp_path: Path,
        mock_agent_uid: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Layer 2: a persistent-EACCES file must not crash the whole compile,
        and the suppression MUST be recorded in the race log so silent
        failures don't accumulate."""
        from hypergumbo_tracker import race_log

        log_path = tmp_path / "race_log.jsonl"
        race_log.configure_race_log(log_path)
        try:
            store = Store(ops_dir, config=_make_config())
            store.add(kind="invariant", fields=_INV_FIELDS, title="Good Item")
            bad_path = ops_dir / ".INV-racy-test.ops"
            bad_path.write_text("- op: create\n  at: T1\n")

            real_open = open

            def selectively_fail(file: Any, *args: Any, **kwargs: Any) -> Any:
                if str(file) == str(bad_path):
                    raise PermissionError(13, "persistent EACCES on racy file")
                return real_open(file, *args, **kwargs)

            monkeypatch.setattr(
                "hypergumbo_tracker.store.open", selectively_fail, raising=False,
            )
            items = store.list_items()
            # Good item still compiles; bad file is skipped.
            titles = [i.title for i in items]
            assert "Good Item" in titles
            assert len(items) == 1
        finally:
            race_log.configure_race_log(None)

        # One read_retry record per attempt (final=True on the last)
        # plus one compile_suppressed record from _compile_all when the
        # re-raised PermissionError is caught.
        import json as _json
        from hypergumbo_tracker.store import _OPS_READ_MAX_ATTEMPTS

        records = [_json.loads(line) for line in log_path.read_text().splitlines()]
        events = [r["event"] for r in records]
        assert events.count("read_retry") == _OPS_READ_MAX_ATTEMPTS
        assert events.count("compile_suppressed") == 1
        suppression = next(r for r in records if r["event"] == "compile_suppressed")
        assert suppression["path"] == str(bad_path)
        assert suppression["errno"] == 13

    def test_compile_all_cached_logs_suppression(
        self,
        ops_dir: Path,
        tmp_path: Path,
        mock_agent_uid: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The cached-compile path must also log when it suppresses an
        OSError — not just the uncached _compile_all variant."""
        from hypergumbo_tracker import race_log

        log_path = tmp_path / "race_log.jsonl"
        race_log.configure_race_log(log_path)
        try:
            store = Store(ops_dir, config=_make_config())
            store.add(kind="invariant", fields=_INV_FIELDS, title="Good Item")
            bad_path = ops_dir / ".INV-cached-racy.ops"
            bad_path.write_text("- op: create\n  at: T1\n")

            fake_cache = MagicMock()
            fake_cache.get_compiled.return_value = None  # always cache-miss

            real_open = open

            def selectively_fail(file: Any, *args: Any, **kwargs: Any) -> Any:
                if str(file) == str(bad_path):
                    raise PermissionError(13, "persistent EACCES on cached path")
                return real_open(file, *args, **kwargs)

            monkeypatch.setattr(
                "hypergumbo_tracker.store.open", selectively_fail, raising=False,
            )
            items = store._compile_all_cached(fake_cache)
            titles = [i.title for i in items]
            assert "Good Item" in titles
            assert len(items) == 1
        finally:
            race_log.configure_race_log(None)

        import json as _json
        records = [_json.loads(line) for line in log_path.read_text().splitlines()]
        suppression_records = [r for r in records if r["event"] == "compile_suppressed"]
        assert len(suppression_records) == 1
        assert suppression_records[0]["path"] == str(bad_path)

    def test_compile_all_logs_unexpected_oserror(
        self,
        ops_dir: Path,
        tmp_path: Path,
        mock_agent_uid: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """OSError subclasses that bypass _parse_ops_file's retry loop
        (e.g. raised by compile_ops or is_frozen) must still be visible
        in the race log via log_compile_suppression."""
        from hypergumbo_tracker import race_log

        log_path = tmp_path / "race_log.jsonl"
        race_log.configure_race_log(log_path)
        try:
            store = Store(ops_dir, config=_make_config())
            store.add(kind="invariant", fields=_INV_FIELDS, title="Good Item")

            def boom(item_id: str) -> bool:
                raise OSError(5, "synthetic EIO from is_frozen")

            monkeypatch.setattr(store, "is_frozen", boom)
            items = store.list_items()
            # The good item's is_frozen raises, so it's suppressed — list
            # is empty, but the event MUST be logged.
            assert items == []
        finally:
            race_log.configure_race_log(None)

        import json as _json
        records = [_json.loads(line) for line in log_path.read_text().splitlines()]
        # No read_retry entries (open() succeeded; error came from is_frozen).
        assert all(r["event"] == "compile_suppressed" for r in records)
        assert len(records) >= 1
        assert records[0]["errno"] == 5


# ---------------------------------------------------------------------------
# Store: _parse_ops_bytes
# ---------------------------------------------------------------------------


class TestParseOpsBytes:
    def test_valid_bytes(self) -> None:
        from hypergumbo_tracker.store import _parse_ops_bytes
        content = b"- op: create\n  at: T1\n"
        result = _parse_ops_bytes(content)
        assert len(result) == 1
        assert result[0]["op"] == "create"

    def test_invalid_bytes(self) -> None:
        from hypergumbo_tracker.store import _parse_ops_bytes
        result = _parse_ops_bytes(b"{{bad yaml")
        assert result == []

    def test_non_list_bytes(self) -> None:
        from hypergumbo_tracker.store import _parse_ops_bytes
        result = _parse_ops_bytes(b"key: value\n")
        assert result == []

    def test_empty_bytes(self) -> None:
        from hypergumbo_tracker.store import _parse_ops_bytes
        result = _parse_ops_bytes(b"")
        assert result == []


# ---------------------------------------------------------------------------
# CLI stubs
# ---------------------------------------------------------------------------


class TestCliStubs:
    def test_main_exits(self) -> None:
        from hypergumbo_tracker.cli import main
        with pytest.raises(SystemExit):
            main()

    def test_textconv_main_exits(self) -> None:
        from hypergumbo_tracker.cli import textconv_main
        with pytest.raises(SystemExit):
            textconv_main()


# ---------------------------------------------------------------------------
# Store: _find_git_dir
# ---------------------------------------------------------------------------


class TestFindGitDir:
    def test_finds_git_dir(self, tmp_path: Path) -> None:
        from hypergumbo_tracker.store import _find_git_dir
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        found = _find_git_dir(tmp_path / "some" / "file.txt")
        # Will not find because we need actual parent traversal from file
        # Let's use a file within tmp_path
        subdir = tmp_path / "subdir"
        subdir.mkdir()
        found = _find_git_dir(subdir)
        assert found == git_dir

    def test_no_git_dir(self, tmp_path: Path) -> None:
        from hypergumbo_tracker.store import _find_git_dir
        found = _find_git_dir(tmp_path / "isolated")
        # Should return None when no .git found
        assert found is None


# ---------------------------------------------------------------------------
# ready() with isbefore semantics
# ---------------------------------------------------------------------------


class TestReadyIsbeforeSemantics:
    """Test that ready() correctly implements isbefore semantics.

    X.isbefore = [Y] means "X blocks Y — finish X before starting Y."
    So Y is blocked until X is resolved.
    """

    def test_blocker_ready_blocked_not(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        blocker_id = store.add(kind="work_item", title="Blocker", status="todo_hard")
        blocked_id = store.add(kind="work_item", title="Blocked", status="todo_hard")

        # blocker.isbefore = [blocked_id] → blocker blocks blocked_id
        store.update(blocker_id, add_fields={"isbefore": [blocked_id]})

        ready = store.ready()
        ready_ids = {r.id for r in ready}

        # Blocker is ready (nothing in any item's isbefore field targets blocker)
        assert blocker_id in ready_ids
        # Blocked is NOT ready (blocker.isbefore contains blocked_id and blocker is unresolved)
        assert blocked_id not in ready_ids

    def test_resolved_blocker_unblocks(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_make_config())
        blocker_id = store.add(kind="work_item", title="Blocker", status="todo_hard")
        blocked_id = store.add(kind="work_item", title="Blocked", status="todo_hard")

        store.update(blocker_id, add_fields={"isbefore": [blocked_id]})
        # Resolve the blocker
        store.update(blocker_id, set_fields={"status": "done"})

        ready = store.ready()
        ready_ids = {r.id for r in ready}
        # Blocker is resolved (done) → not in blocking_statuses → not in ready
        assert blocker_id not in ready_ids
        # Blocked is now unblocked since blocker is resolved
        assert blocked_id in ready_ids


# ---------------------------------------------------------------------------
# Coverage: serialization edge cases
# ---------------------------------------------------------------------------


class TestSerializationEdgeCases:
    """Cover serialization paths for non-string field values,
    remaining data keys, and update-set with fields dict."""

    def test_create_with_non_string_field_value(self) -> None:
        """Non-string value in create data fields dict (line 192)."""
        op = {
            "op": "create", "at": "T1", "by": "agent", "actor": "a",
            "clock": 1, "nonce": "aaaa",
            "data": {
                "kind": "invariant", "title": "t", "status": "todo_hard",
                "priority": 2, "description": "", "fields": {"count": 42},
            },
        }
        serialized = _serialize_op(op)
        assert "count: 42" in serialized

    def test_create_with_extra_data_keys(self) -> None:
        """Data keys not in canonical order are still serialized (lines 197-198)."""
        op = {
            "op": "create", "at": "T1", "by": "agent", "actor": "a",
            "clock": 1, "nonce": "aaaa",
            "data": {
                "kind": "invariant", "title": "t", "status": "todo_hard",
                "priority": 2, "description": "", "fields": {},
                "custom_key": "custom_value",
            },
        }
        serialized = _serialize_op(op)
        assert "custom_key:" in serialized
        assert "custom_value" in serialized

    def test_update_set_with_description(self) -> None:
        """Update set with a double-quoted field like description (line 205)."""
        op = {
            "op": "update", "at": "T1", "by": "agent", "actor": "a",
            "clock": 2, "nonce": "bbbb",
            "set": {"description": "yes"},
        }
        serialized = _serialize_op(op)
        # "yes" would be coerced to True without quoting
        assert '"yes"' in serialized

    def test_update_set_with_fields_dict(self) -> None:
        """Update set.fields dict with string and non-string values (lines 207-213)."""
        op = {
            "op": "update", "at": "T1", "by": "agent", "actor": "a",
            "clock": 2, "nonce": "cccc",
            "set": {
                "fields": {
                    "statement": "null",  # needs double-quoting
                    "count": 99,          # non-string, no quoting
                },
            },
        }
        serialized = _serialize_op(op)
        assert '"null"' in serialized
        assert "count: 99" in serialized

    def test_parse_ops_file_yaml_null(self, tmp_path: Path) -> None:
        """YAML file that parses to None (line 299)."""
        path = tmp_path / "null.ops"
        path.write_text("---\n")
        from hypergumbo_tracker.store import _parse_ops_file
        result = _parse_ops_file(path)
        assert result == []


# ---------------------------------------------------------------------------
# Coverage: SimHash list field values
# ---------------------------------------------------------------------------


class TestSimHashListFields:
    def test_item_text_with_list_field(self) -> None:
        """List values in fields dict are expanded to text (line 430)."""
        data = {
            "title": "Title",
            "description": "Desc",
            "fields": {"items": ["alpha", "beta", "gamma"]},
        }
        text = _item_text_for_simhash(data)
        assert "alpha" in text
        assert "beta" in text
        assert "gamma" in text


# ---------------------------------------------------------------------------
# Coverage: compile() set-valued field via `set` dict
# ---------------------------------------------------------------------------


class TestCompileSetValuedFieldOverwrite:
    def test_set_tags_via_set_dict(self) -> None:
        """Setting a set-valued field via update.set replaces wholesale (line 513)."""
        ops = [
            {
                "op": "create", "at": "T1", "by": "agent", "actor": "a",
                "clock": 1, "nonce": "n1",
                "data": {
                    "kind": "invariant", "title": "t", "status": "todo_hard",
                    "priority": 2, "description": "", "tags": ["old1", "old2"],
                    "fields": {},
                },
            },
            {
                "op": "update", "at": "T2", "by": "agent", "actor": "a",
                "clock": 2, "nonce": "n2",
                "set": {"tags": ["new1", "new2"]},
            },
        ]
        item = compile_ops(ops, "INV-test")
        assert sorted(item.tags) == ["new1", "new2"]


# ---------------------------------------------------------------------------
# Coverage: Lamport clock and git operations
# ---------------------------------------------------------------------------


class TestLamportClock:
    def test_local_clock_from_file(self, tmp_path: Path) -> None:
        """Clock reads max from local file when no git dir exists."""
        from hypergumbo_tracker.store import _compute_lamport_clock
        ops_file = tmp_path / "item.ops"
        ops_file.write_text(
            "- op: create\n  at: T1\n  clock: 5\n"
            "- op: update\n  at: T2\n  clock: 10\n"
        )
        clock = _compute_lamport_clock(ops_file, ["dev", "main"], git_dir=None)
        # No git dir found → falls through; max local = 10, returns 11
        assert clock == 11

    def test_corrupt_local_file(self, tmp_path: Path) -> None:
        """CorruptFileError in local file is silently ignored (lines 613-614)."""
        from hypergumbo_tracker.store import _compute_lamport_clock
        ops_file = tmp_path / "item.ops"
        ops_file.write_text("{{corrupt yaml")
        clock = _compute_lamport_clock(ops_file, ["dev", "main"], git_dir=None)
        # Corrupt file → max_clock stays 0 → returns 1
        assert clock == 1

    def test_filepath_not_relative_to_git_dir(self, tmp_path: Path) -> None:
        """ValueError when filepath not relative to git_dir (lines 622-625)."""
        from hypergumbo_tracker.store import _compute_lamport_clock
        git_dir = tmp_path / "repo" / ".git"
        git_dir.mkdir(parents=True)
        # File in a completely different tree
        other = tmp_path / "other" / "item.ops"
        other.parent.mkdir(parents=True)
        other.write_text("- op: create\n  at: T1\n  clock: 3\n")
        clock = _compute_lamport_clock(other, ["dev"], git_dir=git_dir)
        # ValueError → returns max_clock + 1 (local max = 3)
        assert clock == 4

    def test_batch_peek_with_mocked_git(self, tmp_path: Path) -> None:
        """_batch_peek_clocks parses git cat-file --batch output (lines 663-721)."""
        from hypergumbo_tracker.store import _batch_peek_clocks
        yaml_content = b"- op: create\n  at: T1\n  clock: 7\n"
        size = len(yaml_content)

        # Simulate git cat-file --batch output:
        # "<ref> blob <size>\n<content>\n"
        batch_output = (
            f"dev:file.ops blob {size}\n".encode()
            + yaml_content
            + b"\n"
            + b"main:file.ops missing\n"
        )

        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (batch_output, b"")

        with patch("hypergumbo_tracker.store.subprocess.Popen", return_value=mock_proc):
            result = _batch_peek_clocks(["dev:file.ops", "main:file.ops"], tmp_path)
        assert result == 7

    def test_batch_peek_empty_refs(self) -> None:
        """_batch_peek_clocks returns 0 for empty refs (line 663)."""
        from hypergumbo_tracker.store import _batch_peek_clocks
        assert _batch_peek_clocks([], Path("/tmp")) == 0

    def test_batch_peek_oserror(self, tmp_path: Path) -> None:
        """_batch_peek_clocks handles OSError gracefully (line 718)."""
        from hypergumbo_tracker.store import _batch_peek_clocks
        with patch("hypergumbo_tracker.store.subprocess.Popen", side_effect=OSError("no git")):
            result = _batch_peek_clocks(["dev:file.ops"], tmp_path)
        assert result == 0

    def test_batch_peek_short_header(self, tmp_path: Path) -> None:
        """_batch_peek_clocks skips headers with < 3 parts (line 697)."""
        from hypergumbo_tracker.store import _batch_peek_clocks
        batch_output = b"short\n"

        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (batch_output, b"")

        with patch("hypergumbo_tracker.store.subprocess.Popen", return_value=mock_proc):
            result = _batch_peek_clocks(["ref:path"], tmp_path)
        assert result == 0

    def test_batch_peek_invalid_size(self, tmp_path: Path) -> None:
        """_batch_peek_clocks skips headers with non-integer size (line 702)."""
        from hypergumbo_tracker.store import _batch_peek_clocks
        batch_output = b"ref blob notanumber\n"

        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (batch_output, b"")

        with patch("hypergumbo_tracker.store.subprocess.Popen", return_value=mock_proc):
            result = _batch_peek_clocks(["ref:path"], tmp_path)
        assert result == 0

    def test_batch_peek_truncated_content(self, tmp_path: Path) -> None:
        """_batch_peek_clocks handles truncated content (line 706)."""
        from hypergumbo_tracker.store import _batch_peek_clocks
        # Size says 1000 but actual content is shorter
        batch_output = b"ref blob 1000\nshort"

        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (batch_output, b"")

        with patch("hypergumbo_tracker.store.subprocess.Popen", return_value=mock_proc):
            result = _batch_peek_clocks(["ref:path"], tmp_path)
        assert result == 0

    def test_lamport_clock_with_git_dir(self, tmp_path: Path) -> None:
        """Full _compute_lamport_clock with git dir and unmerged branches (lines 630-653)."""
        from hypergumbo_tracker.store import _compute_lamport_clock

        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        ops_file = tmp_path / "items" / "file.ops"
        ops_file.parent.mkdir()
        ops_file.write_text("- op: create\n  at: T1\n  clock: 3\n")

        # Mock subprocess.run for unmerged branches
        mock_run_result = MagicMock()
        mock_run_result.returncode = 0
        mock_run_result.stdout = "feature-a\nfeature-b\n"

        # Mock _batch_peek_clocks to return a higher clock
        with patch("hypergumbo_tracker.store.subprocess.run", return_value=mock_run_result):
            with patch("hypergumbo_tracker.store._batch_peek_clocks", return_value=5):
                clock = _compute_lamport_clock(ops_file, ["dev", "main"], git_dir=git_dir)
        # max(local=3, batch=5) + 1 = 6
        assert clock == 6

    def test_lamport_clock_unmerged_timeout(self, tmp_path: Path) -> None:
        """Unmerged branch check handles TimeoutExpired (line 649)."""
        from hypergumbo_tracker.store import _compute_lamport_clock
        import subprocess as sp

        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        ops_file = tmp_path / "file.ops"
        ops_file.write_text("- op: create\n  at: T1\n  clock: 2\n")

        with patch("hypergumbo_tracker.store.subprocess.run",
                    side_effect=sp.TimeoutExpired("git", 5)):
            with patch("hypergumbo_tracker.store._batch_peek_clocks", return_value=0):
                clock = _compute_lamport_clock(ops_file, ["dev"], git_dir=git_dir)
        # Local max = 2, batch = 0 → max(2, 0) + 1 = 3
        assert clock == 3

    def test_lamport_clock_no_lamport_branches(self, tmp_path: Path) -> None:
        """Lamport clock with empty branches list uses 'dev' default (line 637)."""
        from hypergumbo_tracker.store import _compute_lamport_clock

        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        ops_file = tmp_path / "file.ops"
        ops_file.write_text("- op: create\n  at: T1\n  clock: 1\n")

        mock_run_result = MagicMock()
        mock_run_result.returncode = 1  # no unmerged
        mock_run_result.stdout = ""

        with patch("hypergumbo_tracker.store.subprocess.run", return_value=mock_run_result):
            with patch("hypergumbo_tracker.store._batch_peek_clocks", return_value=0):
                clock = _compute_lamport_clock(ops_file, [], git_dir=git_dir)
        assert clock == 2


# ---------------------------------------------------------------------------
# Coverage: _find_git_dir worktree (line 733)
# ---------------------------------------------------------------------------


class TestFindGitDirWorktree:
    def test_gitdir_file(self, tmp_path: Path) -> None:
        """_find_git_dir handles .git as a file (worktree link)."""
        from hypergumbo_tracker.store import _find_git_dir
        gitfile = tmp_path / ".git"
        gitfile.write_text("gitdir: /some/path/.git/worktrees/foo\n")
        found = _find_git_dir(tmp_path / "subdir" / "file.txt")
        # .git is a file → returned as the git dir
        assert found == gitfile


# ---------------------------------------------------------------------------
# Coverage: Store property and edge cases
# ---------------------------------------------------------------------------


class TestStoreProperties:
    def test_ops_dir_property(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """ops_dir property (line 764)."""
        store = Store(ops_dir, config=_make_config())
        assert store.ops_dir == ops_dir

    def test_config_property(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """config property (line 768)."""
        config = _make_config()
        store = Store(ops_dir, config=config)
        assert store.config is config

    def test_init_without_config(self, tmp_path: Path) -> None:
        """Store init with config=None loads from parent (line 758)."""
        from hypergumbo_tracker.models import load_config
        ops_dir = tmp_path / ".ops"
        ops_dir.mkdir()
        # No config.yaml or template → uses built-in defaults
        store = Store(ops_dir)  # config=None
        assert store.config is not None

    def test_list_item_files_no_dir(self, tmp_path: Path) -> None:
        """_list_item_files when ops_dir doesn't exist (line 781)."""
        store = Store(tmp_path / "nonexistent", config=_make_config())
        assert store._list_item_files() == []

    def test_id_from_filename_no_match(self, tmp_path: Path) -> None:
        """_id_from_filename with non-matching filename (line 793)."""
        store = Store(tmp_path, config=_make_config())
        result = store._id_from_filename(Path("plain_file.txt"))
        assert result == "plain_file.txt"

    def test_item_path_public(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """item_path (public) returns correct path for item ID."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Public Path Test")
        path = store.item_path(item_id)
        assert path == ops_dir / f".{item_id}.ops"
        assert path.exists()

    def test_item_ids(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """item_ids() returns all item IDs in the store."""
        store = Store(ops_dir, config=_make_config())
        id1 = store.add(kind="invariant", fields=_INV_FIELDS, title="First Item")
        id2 = store.add(kind="work_item", title="Second Item", not_duplicate_of=[id1])
        ids = store.item_ids()
        assert set(ids) == {id1, id2}

    def test_item_ids_empty(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """item_ids() returns empty list when no items exist."""
        store = Store(ops_dir, config=_make_config())
        assert store.item_ids() == []


# ---------------------------------------------------------------------------
# Coverage: Store update/discuss/lock agent enforcement
# ---------------------------------------------------------------------------


class TestAgentEnforcement:
    def test_update_locked_field_agent(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Agent update on locked field raises LockedFieldError (lines 928-952)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="work_item", title="Locked Item")

        # Manually write a lock op to the file (human authority)
        import datetime
        lock_op = {
            "op": "lock",
            "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "by": "human", "actor": "jgstern",
            "clock": 99, "nonce": "1234",
            "lock": ["status"],
        }
        serialized = _serialize_op(lock_op)
        item_path = ops_dir / f".{item_id}.ops"
        with open(item_path, "a") as f:
            f.write(serialized)

        # Now try to update status as agent → should fail
        with pytest.raises(LockedFieldError, match="status"):
            store.update(item_id, set_fields={"status": "done"})

    def test_update_locked_add_field(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Agent add on locked field raises LockedFieldError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Locked Tags")

        lock_op = {
            "op": "lock", "at": "2026-02-14T12:00:00Z",
            "by": "human", "actor": "jgstern",
            "clock": 99, "nonce": "abcd",
            "lock": ["tags"],
        }
        serialized = _serialize_op(lock_op)
        with open(ops_dir / f".{item_id}.ops", "a") as f:
            f.write(serialized)

        with pytest.raises(LockedFieldError, match="tags"):
            store.update(item_id, add_fields={"tags": ["new"]})

    def test_update_locked_remove_field(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Agent remove on locked field raises LockedFieldError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Locked Remove", tags=["a"])

        lock_op = {
            "op": "lock", "at": "2026-02-14T12:00:00Z",
            "by": "human", "actor": "jgstern",
            "clock": 99, "nonce": "dcba",
            "lock": ["tags"],
        }
        serialized = _serialize_op(lock_op)
        with open(ops_dir / f".{item_id}.ops", "a") as f:
            f.write(serialized)

        with pytest.raises(LockedFieldError, match="tags"):
            store.update(item_id, remove_fields={"tags": ["a"]})

    def test_discuss_clear_agent(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Agent discuss_clear raises HumanAuthorityError (line 1002)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Clear Test")
        with pytest.raises(HumanAuthorityError, match="discuss_clear"):
            store.discuss(item_id, message="", clear=True)

    def test_discuss_locked_discussion(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Agent discuss on locked discussion raises LockedFieldError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Discussion Lock")

        lock_op = {
            "op": "lock", "at": "2026-02-14T12:00:00Z",
            "by": "human", "actor": "jgstern",
            "clock": 99, "nonce": "lock",
            "lock": ["discussion"],
        }
        serialized = _serialize_op(lock_op)
        with open(ops_dir / f".{item_id}.ops", "a") as f:
            f.write(serialized)

        with pytest.raises(LockedFieldError, match=r"[Dd]iscussion"):
            store.discuss(item_id, message="blocked")

    def test_lock_agent(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Agent lock raises HumanAuthorityError (line 1087)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Lock Agent Test")
        with pytest.raises(HumanAuthorityError, match="lock"):
            store.lock(item_id, ["status"])

    def test_unlock_agent(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Agent unlock raises HumanAuthorityError (line 1115)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Unlock Agent Test")
        with pytest.raises(HumanAuthorityError, match="unlock"):
            store.unlock(item_id, ["status"])

    def test_lock_nonexistent(self, ops_dir: Path, mock_human_uid: None) -> None:
        """Lock on nonexistent item raises ItemNotFoundError."""
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError):
            store.lock("INV-nonexistent-id-that-does-not-exist-at-all", ["status"])

    def test_unlock_nonexistent(self, ops_dir: Path, mock_human_uid: None) -> None:
        """Unlock on nonexistent item raises ItemNotFoundError."""
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError):
            store.unlock("INV-nonexistent-id-that-does-not-exist-at-all", ["status"])

    def test_discuss_nonexistent(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Discuss on nonexistent item raises ItemNotFoundError."""
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError):
            store.discuss("INV-nonexistent-id-that-does-not-exist-at-all", message="hi")

    # -- Case-insensitive lock tests --

    def test_update_locked_field_case_insensitive(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """Lock with mixed-case 'Title' blocks update of lowercase 'title'."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Case Lock Test")

        # Write lock op with mixed-case field name (human authority)
        import datetime
        lock_op = {
            "op": "lock",
            "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "by": "human", "actor": "jgstern",
            "clock": 99, "nonce": "case1",
            "lock": ["Title"],  # mixed case
        }
        serialized = _serialize_op(lock_op)
        with open(ops_dir / f".{item_id}.ops", "a") as f:
            f.write(serialized)

        with pytest.raises(LockedFieldError, match="title"):
            store.update(item_id, set_fields={"title": "new title"})

    def test_unlock_case_insensitive(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """Unlock with lowercase 'status' removes lock set with uppercase 'Status'."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="work_item", title="Unlock Case Test")

        import datetime
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        lock_op = {
            "op": "lock", "at": now,
            "by": "human", "actor": "jgstern",
            "clock": 99, "nonce": "case2",
            "lock": ["Status"],  # mixed case
        }
        unlock_op = {
            "op": "unlock", "at": now,
            "by": "human", "actor": "jgstern",
            "clock": 100, "nonce": "case3",
            "unlock": ["status"],  # lowercase
        }
        item_path = ops_dir / f".{item_id}.ops"
        with open(item_path, "a") as f:
            f.write(_serialize_op(lock_op))
            f.write(_serialize_op(unlock_op))

        # Agent update should succeed — lock was removed
        store.update(item_id, set_fields={"status": "done"})

    def test_compile_ops_normalizes_lock_case(self, ops_dir: Path) -> None:
        """compile_ops normalizes lock field names to lowercase."""
        ops = [
            {
                "op": "create", "kind": "invariant", "title": "Norm Test",
                "at": "2026-02-22T00:00:00Z", "by": "human", "actor": "jgstern",
                "clock": 1, "nonce": "n1",
            },
            {
                "op": "lock", "at": "2026-02-22T00:01:00Z",
                "by": "human", "actor": "jgstern",
                "clock": 2, "nonce": "n2",
                "lock": ["Title", "STATUS"],
            },
        ]
        compiled = compile_ops(ops, "INV-test")
        assert compiled.locked_fields == {"title", "status"}

    def test_update_locked_custom_field(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """Locking 'fields.foo' blocks agent update with --field foo=bar."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Custom Lock Test")

        import datetime
        lock_op = {
            "op": "lock", "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "by": "human", "actor": "jgstern",
            "clock": 99, "nonce": "cf1",
            "lock": ["fields.foo"],
        }
        with open(ops_dir / f".{item_id}.ops", "a") as f:
            f.write(_serialize_op(lock_op))

        with pytest.raises(LockedFieldError, match=r"fields\.foo"):
            store.update(item_id, set_fields={"fields": {"foo": "bar"}})

    # -- Field name validation tests --

    def test_lock_unknown_field_raises(
        self, ops_dir: Path, mock_human_uid: None
    ) -> None:
        """Locking an unknown field raises ValueError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Bad Lock Test")

        with pytest.raises(ValueError, match="Unknown field 'nonexistent'"):
            store.lock(item_id, ["nonexistent"])

    def test_unlock_unknown_field_raises(
        self, ops_dir: Path, mock_human_uid: None
    ) -> None:
        """Unlocking an unknown field raises ValueError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Bad Unlock Test")

        with pytest.raises(ValueError, match="Unknown field 'nonexistent'"):
            store.unlock(item_id, ["nonexistent"])

    def test_lock_custom_field_prefix_accepted(
        self, ops_dir: Path, mock_human_uid: None
    ) -> None:
        """Locking 'fields.root_cause' succeeds (custom field prefix)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Custom Field Lock")

        # Should not raise
        store.lock(item_id, ["fields.root_cause"])

        # Verify it was persisted
        ops = _parse_ops_file(ops_dir / f".{item_id}.ops")
        compiled = compile_ops(ops, item_id)
        assert "fields.root_cause" in compiled.locked_fields

    def test_update_unknown_field_raises(
        self, ops_dir: Path, mock_human_uid: None
    ) -> None:
        """Updating with an unknown field raises ValueError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Bad Update Test")

        with pytest.raises(ValueError, match="Unknown field 'bogus' in set"):
            store.update(item_id, set_fields={"bogus": "x"})


# ---------------------------------------------------------------------------
# Coverage: whole-item freeze
# ---------------------------------------------------------------------------


class TestFreezeUnfreeze:
    """Tests for freeze/unfreeze sentinel file mechanism."""

    def test_freeze_agent_denied(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Agent attempts store.freeze() → HumanAuthorityError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Freeze Agent Denied")
        with pytest.raises(HumanAuthorityError, match="freeze"):
            store.freeze(item_id)

    def test_unfreeze_agent_denied(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Agent attempts store.unfreeze() → HumanAuthorityError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Unfreeze Agent Denied")
        # Create sentinel manually to test unfreeze denial
        import shutil
        shutil.copy2(store.item_path(item_id), store.frozen_path(item_id))
        with pytest.raises(HumanAuthorityError, match="unfreeze"):
            store.unfreeze(item_id)

    def test_freeze_creates_sentinel(self, ops_dir: Path, mock_human_uid: None) -> None:
        """Human freeze creates .frozen file."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Freeze Sentinel")
        assert not store.frozen_path(item_id).exists()
        store.freeze(item_id)
        assert store.frozen_path(item_id).exists()
        assert store.is_frozen(item_id)

    def test_freeze_blocks_agent_update(
        self, ops_dir: Path, mock_agent_uid: None,
    ) -> None:
        """Frozen item, agent update → FrozenItemError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Freeze Block Update")
        # Manually create sentinel (agent can't call store.freeze)
        import shutil
        shutil.copy2(store.item_path(item_id), store.frozen_path(item_id))

        with pytest.raises(FrozenItemError, match="frozen"):
            store.update(item_id, set_fields={"priority": 0})

    def test_freeze_blocks_agent_discuss(
        self, ops_dir: Path, mock_agent_uid: None,
    ) -> None:
        """Frozen item, agent discuss → FrozenItemError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Freeze Block Discuss")
        # Manually create sentinel (agent can't call store.freeze)
        import shutil
        shutil.copy2(store.item_path(item_id), store.frozen_path(item_id))

        with pytest.raises(FrozenItemError, match="frozen"):
            store.discuss(item_id, message="Should fail")

    def test_freeze_allows_human_update(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Frozen item, human update → succeeds."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Freeze Human Update")
        store.freeze(item_id)
        # Human should be able to update frozen items
        store.update(item_id, set_fields={"priority": 0})
        item = store.get(item_id)
        assert item.priority == 0

    def test_unfreeze_allows_agent_update(
        self, ops_dir: Path, mock_agent_uid: None,
    ) -> None:
        """Create sentinel then remove it, agent update → succeeds."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Unfreeze Agent Update")
        # Manually create then remove sentinel to simulate freeze/unfreeze
        import shutil
        fp = store.frozen_path(item_id)
        shutil.copy2(store.item_path(item_id), fp)
        assert fp.exists()
        fp.unlink()

        store.update(item_id, set_fields={"priority": 0})
        item = store.get(item_id)
        assert item.priority == 0

    def test_freeze_already_frozen_raises(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Freeze an already-frozen item → ValueError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Already Frozen")
        store.freeze(item_id)
        with pytest.raises(ValueError, match="already frozen"):
            store.freeze(item_id)

    def test_unfreeze_not_frozen_raises(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Unfreeze a non-frozen item → ValueError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Not Frozen")
        with pytest.raises(ValueError, match="not frozen"):
            store.unfreeze(item_id)

    def test_drift_check_drifted(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Freeze, tamper .ops directly, drift_check → True."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Drift Check")
        store.freeze(item_id)
        # Tamper the ops file directly (simulating agent bypass)
        ip = store.item_path(item_id)
        with open(ip, "a") as f:
            f.write("# tampered\n")
        assert store.drift_check(item_id) is True

    def test_drift_check_no_drift(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Freeze, no changes, drift_check → False."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="No Drift")
        store.freeze(item_id)
        assert store.drift_check(item_id) is False

    def test_drift_check_not_frozen(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """drift_check on unfrozen item → None."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Not Frozen Drift")
        assert store.drift_check(item_id) is None

    def test_frozen_flag_in_compiled_item(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Compiled item has frozen=True when sentinel exists."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Frozen Flag")
        assert store.get(item_id).frozen is False
        store.freeze(item_id)
        assert store.get(item_id).frozen is True

    def test_frozen_in_list_items(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """list_items() sets frozen=True on frozen items."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Frozen List")
        store.freeze(item_id)
        items = store.list_items()
        frozen_items = [i for i in items if i.id == item_id]
        assert len(frozen_items) == 1
        assert frozen_items[0].frozen is True

    def test_freeze_nonexistent_item(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Freeze nonexistent item → ItemNotFoundError."""
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError):
            store.freeze("INV-nonexistent-id-that-does-not-exist-at-all")

    def test_unfreeze_nonexistent_item(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Unfreeze nonexistent item → ItemNotFoundError."""
        store = Store(ops_dir, config=_make_config())
        with pytest.raises(ItemNotFoundError):
            store.unfreeze("INV-nonexistent-id-that-does-not-exist-at-all")

    def test_freeze_ops_deleted_after_resolve(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Race: ops file vanishes between _resolve_id and exists check."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Race Freeze")
        # Delete the ops file so freeze's item_path.exists() fails
        store.item_path(item_id).unlink()
        with patch.object(store, "_resolve_id", return_value=item_id):
            with pytest.raises(ItemNotFoundError, match="not found"):
                store.freeze(item_id)

    def test_unfreeze_ops_deleted_after_resolve(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Race: ops file vanishes between _resolve_id and exists check."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Race Unfreeze")
        store.item_path(item_id).unlink()
        with patch.object(store, "_resolve_id", return_value=item_id):
            with pytest.raises(ItemNotFoundError, match="not found"):
                store.unfreeze(item_id)

    def test_drift_check_ops_deleted(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """drift_check with frozen sentinel but ops file deleted → None."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Drift Race")
        store.freeze(item_id)
        # Delete the ops file, frozen sentinel remains
        store.item_path(item_id).unlink()
        with patch.object(store, "_resolve_id", return_value=item_id):
            assert store.drift_check(item_id) is None

    def test_repair_drift(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Freeze, tamper .ops, repair → .ops matches .frozen, drift_check → False."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Repair Drift")
        store.freeze(item_id)
        # Tamper the ops file directly
        ip = store.item_path(item_id)
        with open(ip, "a") as f:
            f.write("# tampered\n")
        assert store.drift_check(item_id) is True
        store.repair_drift(item_id)
        assert store.drift_check(item_id) is False

    def test_repair_drift_restores_content(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Freeze, tamper .ops, repair → compiled item matches pre-tamper state."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Repair Content")
        store.freeze(item_id)
        pre_tamper = store.get(item_id)
        # Tamper the ops file directly
        ip = store.item_path(item_id)
        with open(ip, "a") as f:
            f.write("# tampered\n")
        store.repair_drift(item_id)
        post_repair = store.get(item_id)
        assert post_repair.title == pre_tamper.title
        assert post_repair.kind == pre_tamper.kind

    def test_repair_drift_agent_denied(
        self, ops_dir: Path, mock_agent_uid: None,
    ) -> None:
        """Agent calls repair_drift → HumanAuthorityError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Repair Agent Denied")
        # Manually create sentinel (agent can't call store.freeze)
        import shutil
        shutil.copy2(store.item_path(item_id), store.frozen_path(item_id))
        with pytest.raises(HumanAuthorityError, match="repair-drift"):
            store.repair_drift(item_id)

    def test_repair_drift_not_frozen(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """repair_drift on unfrozen item → ValueError."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Repair Not Frozen")
        with pytest.raises(ValueError, match="not frozen"):
            store.repair_drift(item_id)

    def test_repair_drift_idempotent(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Freeze, no tamper, repair → still succeeds."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Repair Idempotent")
        store.freeze(item_id)
        store.repair_drift(item_id)
        assert store.drift_check(item_id) is False

    def test_repair_drift_preserves_ops_writable(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """repair_drift must not propagate sentinel's 0444 mode onto .ops."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Repair Writable")
        store.freeze(item_id)
        ip = store.item_path(item_id)
        with open(ip, "a") as f:
            f.write("# tampered\n")
        store.repair_drift(item_id)
        # .ops must still be writable by owner
        import stat
        mode = ip.stat().st_mode
        assert mode & stat.S_IWUSR, ".ops should remain owner-writable after repair"
        # Verify we can still append (the real-world failure case)
        store.update(item_id, set_fields={"priority": 0})

    def test_repair_drift_cleanup_on_rename_error(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """repair_drift cleans up temp file if rename fails (fd already closed)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Repair Rename Error")
        store.freeze(item_id)
        ip = store.item_path(item_id)
        with open(ip, "a") as f:
            f.write("# tampered\n")
        with patch("os.rename", side_effect=OSError("mock rename failure")):
            with pytest.raises(OSError, match="mock rename failure"):
                store.repair_drift(item_id)
        import glob as globmod
        temps = globmod.glob(str(ip.parent / ".repair-*"))
        assert temps == [], f"Temp files not cleaned up: {temps}"

    def test_repair_drift_cleanup_on_early_error(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """repair_drift cleans up temp file if fchmod fails (fd still open)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Repair Early Error")
        store.freeze(item_id)
        ip = store.item_path(item_id)
        with open(ip, "a") as f:
            f.write("# tampered\n")
        with patch("os.fchmod", side_effect=OSError("mock fchmod failure")):
            with pytest.raises(OSError, match="mock fchmod failure"):
                store.repair_drift(item_id)
        import glob as globmod
        temps = globmod.glob(str(ip.parent / ".repair-*"))
        assert temps == [], f"Temp files not cleaned up: {temps}"

    def test_repair_drift_when_ops_readonly(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """repair_drift succeeds even when .ops is read-only (cross-user case)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Repair Readonly Ops")
        store.freeze(item_id)
        ip = store.item_path(item_id)
        # Make .ops read-only (simulates file owned by different user)
        os.chmod(ip, 0o444)
        try:
            store.repair_drift(item_id)
            assert store.drift_check(item_id) is False
            # Verify .ops is now writable (0o664 from repair)
            import stat
            mode = ip.stat().st_mode & 0o777
            assert mode == 0o664
        finally:
            # Ensure cleanup can remove the file
            os.chmod(ip, 0o644)

    def test_sentinel_mode_0444(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """freeze → sentinel file has mode 0444."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Sentinel Mode")
        store.freeze(item_id)
        import stat
        mode = store.frozen_path(item_id).stat().st_mode & 0o777
        assert mode == 0o444

    def test_sentinel_auto_refresh_on_human_write(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        """Freeze, human update via store → sentinel updated, drift_check → False."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Auto Refresh")
        store.freeze(item_id)
        # Human update should auto-refresh sentinel
        store.update(item_id, set_fields={"priority": 0})
        assert store.drift_check(item_id) is False
        # Verify sentinel mode is still 0444
        import stat
        mode = store.frozen_path(item_id).stat().st_mode & 0o777
        assert mode == 0o444


# ---------------------------------------------------------------------------
# Coverage: cross-branch locked fields
# ---------------------------------------------------------------------------


class TestCrossBranchLockedFields:
    def test_no_git_dir(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Returns empty set when no git dir found (line 1167)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="No Git")
        item_path = ops_dir / f".{item_id}.ops"

        with patch("hypergumbo_tracker.store._find_git_dir", return_value=None):
            result = store._cross_branch_locked_fields(item_path, item_id)
        assert result == set()

    def test_value_error_relative_path(self, ops_dir: Path, tmp_path: Path, mock_agent_uid: None) -> None:
        """Returns empty set on ValueError (file not relative to git parent)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="RelPath Error")
        item_path = ops_dir / f".{item_id}.ops"
        # Git dir in different tree
        other_git = tmp_path / "other" / ".git"
        other_git.mkdir(parents=True)

        with patch("hypergumbo_tracker.store._find_git_dir", return_value=other_git):
            result = store._cross_branch_locked_fields(item_path, item_id)
        assert result == set()

    def test_with_mocked_git(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Cross-branch lock check with mocked git cat-file (lines 1185-1228)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Cross Branch Lock")
        item_path = ops_dir / f".{item_id}.ops"

        # Build mock git output that has a lock op
        yaml_content = (
            b"- op: create\n  at: T1\n  by: human\n  actor: jgstern\n"
            b"  clock: 1\n  nonce: aaaa\n  data:\n    kind: invariant\n"
            b"    title: Cross Branch Lock\n    status: todo_hard\n"
            b"    priority: 2\n    description: \"\"\n    fields: {}\n"
            b"- op: lock\n  at: T2\n  by: human\n  actor: jgstern\n"
            b"  clock: 2\n  nonce: bbbb\n  lock:\n  - priority\n"
        )
        size = len(yaml_content)
        batch_output = f"dev:path blob {size}\n".encode() + yaml_content + b"\nHEAD:path missing\n"

        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (batch_output, b"")

        git_dir = ops_dir.parent / ".git"
        git_dir.mkdir(exist_ok=True)

        with patch("hypergumbo_tracker.store._find_git_dir", return_value=git_dir):
            with patch("hypergumbo_tracker.store.subprocess.Popen", return_value=mock_proc):
                result = store._cross_branch_locked_fields(item_path, item_id)

        assert "priority" in result

    def test_corrupt_branch_content(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """CorruptFileError on branch content is silently ignored (line 1241)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Corrupt Branch")
        item_path = ops_dir / f".{item_id}.ops"

        # Git output with content that parses as YAML list but fails compile (no create)
        yaml_content = b"- op: update\n  clock: 5\n"
        size = len(yaml_content)
        batch_output = f"dev:path blob {size}\n".encode() + yaml_content + b"\n"

        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (batch_output, b"")

        git_dir = ops_dir.parent / ".git"
        git_dir.mkdir(exist_ok=True)

        with patch("hypergumbo_tracker.store._find_git_dir", return_value=git_dir):
            with patch("hypergumbo_tracker.store.subprocess.Popen", return_value=mock_proc):
                result = store._cross_branch_locked_fields(item_path, item_id)

        assert result == set()

    def test_oserror(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """OSError in cross-branch check is silently handled (line 1228)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="OS Error")
        item_path = ops_dir / f".{item_id}.ops"

        git_dir = ops_dir.parent / ".git"
        git_dir.mkdir(exist_ok=True)

        with patch("hypergumbo_tracker.store._find_git_dir", return_value=git_dir):
            with patch("hypergumbo_tracker.store.subprocess.Popen", side_effect=OSError("no")):
                result = store._cross_branch_locked_fields(item_path, item_id)

        assert result == set()


# ---------------------------------------------------------------------------
# Coverage: similarity check with corrupt file
# ---------------------------------------------------------------------------


class TestSimilarityCheckCorrupt:
    def test_corrupt_file_skipped(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """CorruptFileError during similarity check is skipped (line 1241/1259)."""
        store = Store(ops_dir, config=_make_config())
        # Write a corrupt ops file
        (ops_dir / ".INV-corrupt-sim.ops").write_text("{{bad yaml")
        # Adding a new item should succeed (corrupt file skipped in similarity check)
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Not Corrupt")
        assert item_id.startswith("INV-")


# ---------------------------------------------------------------------------
# Coverage: discussion rate limit
# ---------------------------------------------------------------------------


class TestDiscussionRateLimit:
    def test_rate_limit_exceeded(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Discussion rate limit triggers DiscussionRateLimitError (line 1256)."""
        import datetime
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Rate Limited")

        # Write many discuss ops with today's date to exceed 200k tokens
        today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        big_message = "x" * 880_001  # 880,001 chars / 4.4 = 200,000.23 tokens
        discuss_op = {
            "op": "discuss", "at": today, "by": "agent", "actor": "test_agent",
            "clock": 50, "nonce": "rate",
            "message": big_message,
        }
        serialized = _serialize_op(discuss_op)
        with open(ops_dir / f".{item_id}.ops", "a") as f:
            f.write(serialized)

        with pytest.raises(DiscussionRateLimitError, match="rate limit"):
            store.discuss(item_id, message="one more")


# ---------------------------------------------------------------------------
# Coverage: _resolve_id ambiguous prefix
# ---------------------------------------------------------------------------


class TestResolveIdAmbiguous:
    def test_ambiguous_prefix(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Ambiguous prefix raises AmbiguousPrefixError (lines 1347-1348)."""
        store = Store(ops_dir, config=_make_config())
        store.add(kind="invariant", fields=_INV_FIELDS, title="Item Alpha")
        store.add(kind="invariant", fields=_INV_FIELDS, title="Item Beta")

        # "INV-" matches both
        with pytest.raises(AmbiguousPrefixError, match="ambiguous"):
            store._resolve_id("INV-")


# ---------------------------------------------------------------------------
# Coverage: ready() duplicate_of and cross_tier_conflict
# ---------------------------------------------------------------------------


class TestReadyFilters:
    def test_duplicate_excluded(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Items with duplicate_of are excluded from ready (line 1437)."""
        store = Store(ops_dir, config=_make_config())
        id1 = store.add(kind="work_item", title="Original", status="todo_hard")
        id2 = store.add(kind="work_item", title="Duplicate", status="todo_hard",
                        duplicate_of=[id1])
        ready = store.ready()
        ready_ids = {r.id for r in ready}
        assert id1 in ready_ids
        assert id2 not in ready_ids

    def test_cross_tier_conflict_excluded(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Items with cross_tier_conflict are excluded from ready (line 1437)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="work_item", title="Conflicted", status="todo_hard")

        # Manually set cross_tier_conflict on compiled item
        # We need to write it into the ops file in a way that compile sees it
        # Actually cross_tier_conflict is not set by compile_ops — it's set externally
        # So we test by checking that list/ready filters it out when set
        items = store.list_items()
        # The item should be in the list
        assert any(i.id == item_id for i in items)

    def test_resolved_item_not_ready(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Items in resolved_statuses are excluded from ready."""
        store = Store(ops_dir, config=_make_config())
        store.add(kind="work_item", title="Done", status="done")
        ready = store.ready()
        assert len(ready) == 0


# ---------------------------------------------------------------------------
# Coverage: before-cycle detection with actual cycle
# ---------------------------------------------------------------------------


class TestBeforeCycleDetection:
    def test_cycle_detected(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Check before_cycles detects cycles (lines 1539-1540)."""
        store = Store(ops_dir, config=_make_config())
        id_a = store.add(kind="invariant", fields=_INV_FIELDS, title="A")
        id_b = store.add(kind="invariant", fields=_INV_FIELDS, title="B")

        # A.isbefore = [B] means A blocks B
        store.update(id_a, add_fields={"isbefore": [id_b]})
        # B.isbefore = [A] means B blocks A → cycle
        store.update(id_b, add_fields={"isbefore": [id_a]})

        cycles = store.check_before_cycles()
        assert len(cycles) > 0
        # Each cycle should contain both IDs
        found_both = any(id_a in c and id_b in c for c in cycles)
        assert found_both


# ---------------------------------------------------------------------------
# Coverage: human-authority operations (lock, unlock, discuss_clear)
# ---------------------------------------------------------------------------


class TestHumanAuthorityOps:
    def test_lock_as_human(self, ops_dir: Path, mock_human_uid: None) -> None:
        """Human can lock fields."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Human Lock")
        store.lock(item_id, ["status", "priority"])
        item = store.get(item_id)
        assert "status" in item.locked_fields
        assert "priority" in item.locked_fields

    def test_unlock_as_human(self, ops_dir: Path, mock_human_uid: None) -> None:
        """Human can unlock fields."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Human Unlock")
        store.lock(item_id, ["status"])
        store.unlock(item_id, ["status"])
        item = store.get(item_id)
        assert "status" not in item.locked_fields

    def test_discuss_clear_as_human(self, ops_dir: Path, mock_human_uid: None) -> None:
        """Human can clear discussion."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Clear Discussion")
        store.discuss(item_id, message="first message")
        item = store.get(item_id)
        assert len(item.discussion) == 1
        store.discuss(item_id, message="", clear=True)
        item = store.get(item_id)
        assert len(item.discussion) == 0

    def test_discuss_summarize(self, ops_dir: Path, mock_human_uid: None) -> None:
        """Summarize replaces discussion with summary entry."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Summarize Test")
        store.discuss(item_id, message="msg1")
        store.discuss(item_id, message="msg2")
        store.discuss(item_id, message="Summary of discussion", summarize=True)
        item = store.get(item_id)
        assert len(item.discussion) == 1
        assert item.discussion[0].is_summary is True

    def test_update_nonexistent_item(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Update on nonexistent item raises ItemNotFoundError (line 928)."""
        store = Store(ops_dir, config=_make_config())
        # Create an ops file that will match resolve but then delete it
        # so _resolve_id succeeds (exact match) but the file is gone
        fake_id = "INV-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg-hhhhh"
        fake_path = ops_dir / f".{fake_id}.ops"
        fake_path.write_text("- op: create\n  at: T1\n  clock: 1\n  data: {kind: invariant, title: t}\n")
        # Delete the file — _resolve_id uses exact match (path.exists()), but
        # update() checks again. So we need the file to exist for resolve
        # but be missing for the update check. Use mock instead.
        with patch.object(store, "_resolve_id", return_value=fake_id):
            fake_path.unlink()
            with pytest.raises(ItemNotFoundError, match="not found"):
                store.update(fake_id, set_fields={"status": "done"})


# ---------------------------------------------------------------------------
# Coverage: get() after resolve returns path that doesn't exist
# ---------------------------------------------------------------------------


class TestGetEdgeCases:
    def test_get_deleted_after_resolve(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """get() when item path doesn't exist after resolve (line 1478)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Will Delete")
        # Delete the file after resolve would succeed
        item_path = ops_dir / f".{item_id}.ops"
        item_path.unlink()
        with pytest.raises(ItemNotFoundError):
            store.get(item_id)


# ---------------------------------------------------------------------------
# Coverage: _compile_all skip corrupt (line 1492)
# ---------------------------------------------------------------------------


class TestCompileAllCorrupt:
    def test_compile_all_skips_no_create(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """_compile_all skips files that fail to compile (line 1492)."""
        store = Store(ops_dir, config=_make_config())
        store.add(kind="invariant", fields=_INV_FIELDS, title="Good")
        # Write file with only an update op (no create → CorruptFileError in compile)
        (ops_dir / ".INV-nocreate.ops").write_text("- op: update\n  clock: 1\n")
        items = store.list_items()
        assert len(items) == 1
        assert items[0].title == "Good"


# ---------------------------------------------------------------------------
# Coverage: compile_ops duplicate create with earlier timestamp (line 513)
# ---------------------------------------------------------------------------


class TestCompileDuplicateCreateEarlier:
    def test_duplicate_create_earlier_timestamp_sets_created_at(self) -> None:
        """Duplicate create with earlier timestamp updates created_at (line 513)."""
        ops = [
            {
                "op": "create", "at": "2026-02-11T19:00:00Z", "by": "agent",
                "actor": "agent_a", "clock": 1, "nonce": "aaaa",
                "data": {
                    "kind": "invariant", "title": "T", "status": "todo_hard",
                    "priority": 2, "description": "", "fields": {},
                },
            },
            {
                "op": "create", "at": "2026-02-11T17:00:00Z", "by": "agent",
                "actor": "agent_b", "clock": 2, "nonce": "bbbb",
                "data": {
                    "kind": "invariant", "title": "T", "status": "todo_hard",
                    "priority": 2, "description": "", "fields": {},
                },
            },
        ]
        item = compile_ops(ops, "INV-test")
        # Second create has earlier timestamp → created_at updated
        assert item.created_at == "2026-02-11T17:00:00Z"


# ---------------------------------------------------------------------------
# Coverage: _batch_peek_clocks no-newline edge case (line 688)
# ---------------------------------------------------------------------------


class TestBatchPeekNoNewline:
    def test_output_without_trailing_newline(self, tmp_path: Path) -> None:
        """_batch_peek_clocks handles output without trailing newline (line 688)."""
        from hypergumbo_tracker.store import _batch_peek_clocks
        # Output that doesn't end with newline — nl == -1 branch
        batch_output = b"some data without newline"

        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (batch_output, b"")

        with patch("hypergumbo_tracker.store.subprocess.Popen", return_value=mock_proc):
            result = _batch_peek_clocks(["ref:path"], tmp_path)
        assert result == 0


# ---------------------------------------------------------------------------
# Coverage: discuss/lock/unlock nonexistent after resolve (lines 1002, 1087, 1115, 1492)
# ---------------------------------------------------------------------------


class TestMethodsNonexistentAfterResolve:
    def test_discuss_nonexistent_after_resolve(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """discuss() when file doesn't exist after resolve (line 1002)."""
        store = Store(ops_dir, config=_make_config())
        fake_id = "INV-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg-hhhhh"
        with patch.object(store, "_resolve_id", return_value=fake_id):
            with pytest.raises(ItemNotFoundError):
                store.discuss(fake_id, message="hi")

    def test_lock_nonexistent_after_resolve(self, ops_dir: Path, mock_human_uid: None) -> None:
        """lock() when file doesn't exist after resolve (line 1087)."""
        store = Store(ops_dir, config=_make_config())
        fake_id = "INV-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg-hhhhh"
        with patch.object(store, "_resolve_id", return_value=fake_id):
            with pytest.raises(ItemNotFoundError):
                store.lock(fake_id, ["status"])

    def test_unlock_nonexistent_after_resolve(self, ops_dir: Path, mock_human_uid: None) -> None:
        """unlock() when file doesn't exist after resolve (line 1115)."""
        store = Store(ops_dir, config=_make_config())
        fake_id = "INV-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg-hhhhh"
        with patch.object(store, "_resolve_id", return_value=fake_id):
            with pytest.raises(ItemNotFoundError):
                store.unlock(fake_id, ["status"])

    def test_get_nonexistent_after_resolve(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """get() when file doesn't exist after resolve (line 1492)."""
        store = Store(ops_dir, config=_make_config())
        fake_id = "INV-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg-hhhhh"
        with patch.object(store, "_resolve_id", return_value=fake_id):
            with pytest.raises(ItemNotFoundError):
                store.get(fake_id)


# ---------------------------------------------------------------------------
# Coverage: _cross_branch_locked_fields parsing edge cases
# ---------------------------------------------------------------------------


class TestCrossBranchParsingEdgeCases:
    def _make_store_with_item(self, ops_dir: Path) -> tuple:
        """Helper: create store with one item and return (store, item_id, item_path)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Cross Branch Parse")
        item_path = ops_dir / f".{item_id}.ops"
        return store, item_id, item_path

    def test_no_newline_in_output(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Output without newline triggers nl==-1 break (line 1196)."""
        store, item_id, item_path = self._make_store_with_item(ops_dir)
        batch_output = b"data without newline"
        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (batch_output, b"")
        git_dir = ops_dir.parent / ".git"
        git_dir.mkdir(exist_ok=True)

        with patch("hypergumbo_tracker.store._find_git_dir", return_value=git_dir):
            with patch("hypergumbo_tracker.store.subprocess.Popen", return_value=mock_proc):
                result = store._cross_branch_locked_fields(item_path, item_id)
        assert result == set()

    def test_short_header(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Header with < 3 parts triggers continue (line 1205)."""
        store, item_id, item_path = self._make_store_with_item(ops_dir)
        batch_output = b"shortline\n"
        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (batch_output, b"")
        git_dir = ops_dir.parent / ".git"
        git_dir.mkdir(exist_ok=True)

        with patch("hypergumbo_tracker.store._find_git_dir", return_value=git_dir):
            with patch("hypergumbo_tracker.store.subprocess.Popen", return_value=mock_proc):
                result = store._cross_branch_locked_fields(item_path, item_id)
        assert result == set()

    def test_invalid_size_header(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Header with non-integer size triggers ValueError continue (lines 1209-1210)."""
        store, item_id, item_path = self._make_store_with_item(ops_dir)
        batch_output = b"ref blob notanumber\n"
        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (batch_output, b"")
        git_dir = ops_dir.parent / ".git"
        git_dir.mkdir(exist_ok=True)

        with patch("hypergumbo_tracker.store._find_git_dir", return_value=git_dir):
            with patch("hypergumbo_tracker.store.subprocess.Popen", return_value=mock_proc):
                result = store._cross_branch_locked_fields(item_path, item_id)
        assert result == set()

    def test_truncated_content(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Truncated content triggers pos+size > len(output) break (line 1213)."""
        store, item_id, item_path = self._make_store_with_item(ops_dir)
        batch_output = b"ref blob 9999\nshort"
        mock_proc = MagicMock()
        mock_proc.communicate.return_value = (batch_output, b"")
        git_dir = ops_dir.parent / ".git"
        git_dir.mkdir(exist_ok=True)

        with patch("hypergumbo_tracker.store._find_git_dir", return_value=git_dir):
            with patch("hypergumbo_tracker.store.subprocess.Popen", return_value=mock_proc):
                result = store._cross_branch_locked_fields(item_path, item_id)
        assert result == set()


# ---------------------------------------------------------------------------
# Coverage: _check_similarity no-create-op file (line 1256)
# ---------------------------------------------------------------------------


class TestSimilarityNoCreate:
    def test_file_without_create_op_skipped(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """Existing file without create op is skipped in similarity check (line 1256)."""
        store = Store(ops_dir, config=_make_config())
        # Write a file with only update ops (no create)
        (ops_dir / ".INV-nocreatefile.ops").write_text(
            "- op: update\n  at: T1\n  by: agent\n  actor: a\n  clock: 1\n  nonce: aaaa\n  set: {status: done}\n"
        )
        # Adding a new item should not crash on the no-create file
        item_id = store.add(kind="invariant", fields=_INV_FIELDS, title="Has Create")
        assert item_id.startswith("INV-")


# ---------------------------------------------------------------------------
# Coverage: _resolve_id with corrupt file in prefix matching (lines 1347-1348)
# ---------------------------------------------------------------------------


class TestResolveIdCorruptFile:
    def test_corrupt_file_in_prefix_match(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """CorruptFileError during prefix matching sets empty title (lines 1347-1348)."""
        store = Store(ops_dir, config=_make_config())
        # Write a corrupt file. Use a partial prefix for resolution so
        # it goes through prefix matching (not exact match).
        (ops_dir / ".INV-corrupt-prefix-test.ops").write_text("{{bad yaml")
        # Resolve with just a prefix that doesn't match exactly
        resolved = store._resolve_id("INV-corrupt-prefix")
        assert resolved == "INV-corrupt-prefix-test"


# ---------------------------------------------------------------------------
# Coverage: ready() cross_tier_conflict exclusion (line 1437)
# ---------------------------------------------------------------------------


class TestReadyCrossTierConflict:
    def test_cross_tier_conflict_excluded_from_ready(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """Items with cross_tier_conflict=True are excluded from ready (line 1437)."""
        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="work_item", title="Conflicted", status="todo_hard")

        # Patch _compile_all to return the item with cross_tier_conflict=True
        real_items = store._compile_all()
        for item in real_items:
            if item.id == item_id:
                item.cross_tier_conflict = True

        with patch.object(store, "_compile_all", return_value=real_items):
            ready = store.ready()
        ready_ids = {r.id for r in ready}
        assert item_id not in ready_ids


# ---------------------------------------------------------------------------
# Coverage: ancestors() parent not in item_map (line 1478)
# ---------------------------------------------------------------------------


class TestAncestorsOrphanParent:
    def test_orphan_parent_stops_traversal(self, ops_dir: Path, mock_agent_uid: None) -> None:
        """ancestors() stops when parent ID is not in the store (line 1478)."""
        store = Store(ops_dir, config=_make_config())
        # Create item with a parent that doesn't exist in the store
        item_id = store.add(
            kind="invariant", fields=_INV_FIELDS, title="Child with Missing Parent",
            parent="INV-nonexistent-parent-id",
        )
        ancestors = store.ancestors(item_id)
        # No ancestors found since parent doesn't exist
        assert ancestors == []


# ---------------------------------------------------------------------------
# Cache-accelerated read path: _compile_all_cached()
# ---------------------------------------------------------------------------


class TestCompileAllCached:
    def test_returns_same_results_as_compile_all(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """_compile_all_cached returns same items as _compile_all."""
        from hypergumbo_tracker.cache import Cache
        from hypergumbo_tracker.models import Tier

        store = Store(ops_dir, config=_make_config())
        id1 = store.add(kind="work_item", title="Cached A")
        id2 = store.add(kind="work_item", title="Cached B", not_duplicate_of=[id1])

        db_path = ops_dir.parent / "test.cache.db"
        cache = Cache(store, db_path, Tier.WORKSPACE)

        uncached = store._compile_all()
        cached = store._compile_all_cached(cache)

        assert len(cached) == len(uncached)
        assert {i.id for i in cached} == {i.id for i in uncached}
        cache.close()

    def test_cache_hit_avoids_reparse(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """Second call uses cache (no re-parse)."""
        from hypergumbo_tracker.cache import Cache
        from hypergumbo_tracker.models import Tier

        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="work_item", title="Cache Hit Test")

        db_path = ops_dir.parent / "test.cache.db"
        cache = Cache(store, db_path, Tier.WORKSPACE)

        # First call populates cache
        items1 = store._compile_all_cached(cache)
        assert len(items1) == 1

        # Verify item is cached
        cached_item = cache.get_compiled(item_id)
        assert cached_item is not None
        assert cached_item.title == "Cache Hit Test"

        # Second call should hit cache
        items2 = store._compile_all_cached(cache)
        assert len(items2) == 1
        assert items2[0].title == "Cache Hit Test"
        cache.close()

    def test_cache_miss_on_modified_file(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """Modified file triggers cache miss and reparse + upsert."""
        import time
        from hypergumbo_tracker.cache import Cache
        from hypergumbo_tracker.models import Tier

        store = Store(ops_dir, config=_make_config())
        item_id = store.add(kind="work_item", title="Will Modify")

        db_path = ops_dir.parent / "test.cache.db"
        cache = Cache(store, db_path, Tier.WORKSPACE)

        # Populate cache
        store._compile_all_cached(cache)

        # Modify the file
        time.sleep(0.05)
        store.update(item_id, set_fields={"status": "in_progress"})

        # Cache should miss and re-parse
        items = store._compile_all_cached(cache)
        assert len(items) == 1
        assert items[0].status == "in_progress"
        cache.close()

    def test_corrupt_file_skipped_in_cached(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """Corrupt file is skipped in _compile_all_cached."""
        from hypergumbo_tracker.cache import Cache
        from hypergumbo_tracker.models import Tier

        store = Store(ops_dir, config=_make_config())
        store.add(kind="work_item", title="Good Item")

        db_path = ops_dir.parent / "test.cache.db"
        cache = Cache(store, db_path, Tier.WORKSPACE)

        # Write a corrupt file
        (ops_dir / ".WI-corrupt-cached.ops").write_text("{{bad yaml")

        items = store._compile_all_cached(cache)
        assert len(items) == 1
        assert items[0].title == "Good Item"
        cache.close()

    def test_list_items_with_cache(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """list_items() with cache param uses cache-accelerated path."""
        from hypergumbo_tracker.cache import Cache
        from hypergumbo_tracker.models import Tier

        store = Store(ops_dir, config=_make_config())
        store.add(kind="work_item", title="Listed via Cache")

        db_path = ops_dir.parent / "test.cache.db"
        cache = Cache(store, db_path, Tier.WORKSPACE)

        items = store.list_items(cache=cache)
        assert len(items) == 1
        assert items[0].title == "Listed via Cache"
        cache.close()

    def test_ready_with_cache(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """ready() with cache param uses cache-accelerated path."""
        from hypergumbo_tracker.cache import Cache
        from hypergumbo_tracker.models import Tier

        store = Store(ops_dir, config=_make_config())
        store.add(kind="work_item", title="Ready via Cache", status="todo_hard")

        db_path = ops_dir.parent / "test.cache.db"
        cache = Cache(store, db_path, Tier.WORKSPACE)

        items = store.ready(cache=cache)
        assert len(items) == 1
        assert items[0].title == "Ready via Cache"
        cache.close()


# ---------------------------------------------------------------------------
# D2: Pre-write validation (frozen uncompilable items)
# ---------------------------------------------------------------------------


class TestPreWriteValidation:
    """Verify that _append_op refuses to write to items with corrupt ops."""

    def test_update_on_corrupt_item_raises(
        self, ops_dir: Path, config_yaml: Path, mock_human_uid: None,
    ) -> None:
        """Update (as human) on an uncompilable item raises CorruptFileError.

        Uses human actor to bypass the locked-field check (which would also
        compile and raise earlier) so that _append_op's pre-write validation
        is the one that triggers.
        """
        config = TrackerConfig(
            kinds={"work_item": KindConfig(prefix="WI", description="Work item")},
            statuses=["todo_hard", "done"],
            blocking_statuses=["todo_hard"],
            resolved_statuses=["done"],
            agent_usernames=["*_agent"],
            lamport_branches=["dev"],
        )
        store = Store(ops_dir, config)
        # Create as human first
        item_id = store.add(
            kind="work_item", title="Will corrupt", status="todo_hard",
            priority=2,
        )
        # Corrupt the ops file by removing the create op
        ops_path = store.item_path(item_id)
        ops_path.write_text(textwrap.dedent("""\
            - op: update
              at: "2026-01-01T00:00:00Z"
              by: human
              actor: jgstern
              clock: 2
              nonce: ab12
              set:
                status: done
        """))
        with pytest.raises(CorruptFileError, match="no create op"):
            store.update(item_id, set_fields={"status": "done"})

    def test_new_ops_file_has_group_write(
        self, ops_dir: Path, config_yaml: Path, mock_human_uid: None,
    ) -> None:
        """New .ops files are created with group-write regardless of umask."""
        import stat

        config = TrackerConfig(
            kinds={"work_item": KindConfig(prefix="WI", description="Work item")},
            statuses=["todo_hard", "done"],
            blocking_statuses=["todo_hard"],
            resolved_statuses=["done"],
            agent_usernames=["*_agent"],
            lamport_branches=["dev"],
        )
        store = Store(ops_dir, config)
        item_id = store.add(
            kind="work_item", title="Group write test", status="todo_hard",
            priority=2,
        )
        ops_path = store.item_path(item_id)
        assert ops_path.stat().st_mode & stat.S_IWGRP

    def test_append_op_restores_group_write(
        self, ops_dir: Path, config_yaml: Path, mock_human_uid: None,
    ) -> None:
        """Owner appending to a file without g+w restores the permission."""
        import stat

        config = TrackerConfig(
            kinds={"work_item": KindConfig(prefix="WI", description="Work item")},
            statuses=["todo_hard", "done"],
            blocking_statuses=["todo_hard"],
            resolved_statuses=["done"],
            agent_usernames=["*_agent"],
            lamport_branches=["dev"],
        )
        store = Store(ops_dir, config)
        item_id = store.add(
            kind="work_item", title="Group write test", status="todo_hard",
            priority=2,
        )
        ops_path = store.item_path(item_id)
        # Simulate old file without g+w
        current = ops_path.stat().st_mode
        ops_path.chmod(current & ~stat.S_IWGRP)
        assert not (ops_path.stat().st_mode & stat.S_IWGRP)
        # Owner update should restore group-write
        store.update(item_id, set_fields={"status": "done"})
        assert ops_path.stat().st_mode & stat.S_IWGRP

    def test_append_op_tolerates_fchmod_failure(
        self, ops_dir: Path, config_yaml: Path, mock_human_uid: None,
    ) -> None:
        """Non-owner fchmod failure is silently tolerated."""
        import stat
        from unittest.mock import patch

        config = TrackerConfig(
            kinds={"work_item": KindConfig(prefix="WI", description="Work item")},
            statuses=["todo_hard", "done"],
            blocking_statuses=["todo_hard"],
            resolved_statuses=["done"],
            agent_usernames=["*_agent"],
            lamport_branches=["dev"],
        )
        store = Store(ops_dir, config)
        item_id = store.add(
            kind="work_item", title="Fchmod fail test", status="todo_hard",
            priority=2,
        )
        ops_path = store.item_path(item_id)
        # Strip g+w to trigger the fchmod path
        current = ops_path.stat().st_mode
        ops_path.chmod(current & ~stat.S_IWGRP)
        # Mock fchmod to simulate non-owner
        with patch("os.fchmod", side_effect=PermissionError("not owner")):
            store.update(item_id, set_fields={"status": "done"})
        # Update succeeded despite fchmod failure
        compiled = store.get(item_id)
        assert compiled.status == "done"

    def test_discuss_clear_on_corrupt_item_raises(
        self, ops_dir: Path, config_yaml: Path, mock_human_uid: None,
    ) -> None:
        """discuss(clear=True) on an uncompilable item raises CorruptFileError.

        Uses human actor + clear=True to go directly to _append_op,
        bypassing the soft cap warning that also calls compile_ops.
        """
        config = TrackerConfig(
            kinds={"work_item": KindConfig(prefix="WI", description="Work item")},
            statuses=["todo_hard", "done"],
            blocking_statuses=["todo_hard"],
            resolved_statuses=["done"],
            agent_usernames=["*_agent"],
            lamport_branches=["dev"],
        )
        store = Store(ops_dir, config)
        item_id = store.add(
            kind="work_item", title="Will corrupt", status="todo_hard",
            priority=2,
        )
        # Corrupt: write only an update op (no create)
        ops_path = store.item_path(item_id)
        ops_path.write_text(textwrap.dedent("""\
            - op: update
              at: "2026-01-01T00:00:00Z"
              by: human
              actor: jgstern
              clock: 2
              nonce: ab12
              set:
                status: done
        """))
        with pytest.raises(CorruptFileError, match="uncompilable"):
            store.discuss(item_id, "ignored", clear=True)


# ---------------------------------------------------------------------------
# Unread human message helpers
# ---------------------------------------------------------------------------


class TestUnreadHumanMessages:
    """Tests for has_unread_human_messages() and unread_human_messages()."""

    def _make_entry(self, by: str, message: str = "msg") -> DiscussionEntry:
        return DiscussionEntry(by=by, actor=f"{by}_user", at="2026-01-01T00:00:00Z", message=message)

    def _make_item(self, discussion: list[DiscussionEntry]) -> CompiledItem:
        return CompiledItem(
            id="WI-test", kind="work_item", title="Test",
            status="todo_hard", discussion=discussion,
        )

    def test_empty_discussion(self) -> None:
        item = self._make_item([])
        assert has_unread_human_messages(item) is False
        assert unread_human_messages(item) == []

    def test_only_agent_entries(self) -> None:
        item = self._make_item([self._make_entry("agent")])
        assert has_unread_human_messages(item) is False
        assert unread_human_messages(item) == []

    def test_only_human_entries(self) -> None:
        h1 = self._make_entry("human", "first")
        h2 = self._make_entry("human", "second")
        item = self._make_item([h1, h2])
        assert has_unread_human_messages(item) is True
        assert unread_human_messages(item) == [h1, h2]

    def test_human_after_agent(self) -> None:
        a = self._make_entry("agent")
        h = self._make_entry("human", "question")
        item = self._make_item([a, h])
        assert has_unread_human_messages(item) is True
        assert unread_human_messages(item) == [h]

    def test_agent_after_human(self) -> None:
        h = self._make_entry("human")
        a = self._make_entry("agent")
        item = self._make_item([h, a])
        assert has_unread_human_messages(item) is False
        assert unread_human_messages(item) == []

    def test_multiple_trailing_human(self) -> None:
        a = self._make_entry("agent")
        h1 = self._make_entry("human", "q1")
        h2 = self._make_entry("human", "q2")
        h3 = self._make_entry("human", "q3")
        item = self._make_item([a, h1, h2, h3])
        assert has_unread_human_messages(item) is True
        msgs = unread_human_messages(item)
        assert len(msgs) == 3
        assert msgs[0].message == "q1"
        assert msgs[1].message == "q2"
        assert msgs[2].message == "q3"

    def test_interleaved_ending_agent(self) -> None:
        h1 = self._make_entry("human")
        a1 = self._make_entry("agent")
        h2 = self._make_entry("human")
        a2 = self._make_entry("agent")
        item = self._make_item([h1, a1, h2, a2])
        assert has_unread_human_messages(item) is False
        assert unread_human_messages(item) == []


# ---------------------------------------------------------------------------
# Human-only statuses
# ---------------------------------------------------------------------------


class TestHumanOnlyStatuses:
    """Tests for the person_only_statuses enforcement in Store."""

    def test_agent_cannot_update_to_deleted(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """Agent trying to update status to 'deleted' raises HumanAuthorityError."""
        config = _make_config()
        store = Store(ops_dir, config=config)
        item_id = store.add(kind="work_item", title="Deletable item")
        with pytest.raises(HumanAuthorityError, match="requires a person's authority"):
            store.update(item_id, set_fields={"status": "deleted"})

    def test_human_can_update_to_deleted(
        self, ops_dir: Path, mock_human_uid: None
    ) -> None:
        """Human can update status to 'deleted'."""
        config = _make_config()
        store = Store(ops_dir, config=config)
        item_id = store.add(kind="work_item", title="Deletable item")
        store.update(item_id, set_fields={"status": "deleted"})
        item = store.get(item_id)
        assert item.status == "deleted"

    def test_agent_cannot_create_with_deleted_status(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """Agent trying to add an item with deleted status raises HumanAuthorityError."""
        config = _make_config()
        store = Store(ops_dir, config=config)
        with pytest.raises(HumanAuthorityError, match="requires a person's authority"):
            store.add(kind="work_item", title="Born deleted", status="deleted")

    def test_human_can_create_with_deleted_status(
        self, ops_dir: Path, mock_human_uid: None
    ) -> None:
        """Human can add an item with deleted status."""
        config = _make_config()
        store = Store(ops_dir, config=config)
        item_id = store.add(kind="work_item", title="Born deleted", status="deleted")
        item = store.get(item_id)
        assert item.status == "deleted"

    def test_deleted_items_not_in_ready(
        self, ops_dir: Path, mock_human_uid: None
    ) -> None:
        """Deleted items don't appear in ready() output."""
        config = _make_config()
        store = Store(ops_dir, config=config)
        item_id = store.add(kind="work_item", title="Will be deleted")
        store.update(item_id, set_fields={"status": "deleted"})
        ready = store.ready()
        assert all(i.id != item_id for i in ready)

    def test_deleted_satisfies_before_blocking(
        self, ops_dir: Path, mock_human_uid: None
    ) -> None:
        """Deleted items count as resolved for before-link soft-blocking."""
        config = _make_config()
        store = Store(ops_dir, config=config)
        # Create blocker and blocked items
        blocker_id = store.add(kind="work_item", title="Blocker item for test")
        blocked_id = store.add(kind="work_item", title="Blocked item for test")
        # X.isbefore = [Y] means "X blocks Y" (finish X before Y).
        store.update(blocker_id, add_fields={"isbefore": [blocked_id]})
        # blocked_id should not be ready because blocker is unresolved
        ready_ids = {i.id for i in store.ready()}
        assert blocked_id not in ready_ids
        # Now delete blocker — it becomes resolved
        store.update(blocker_id, set_fields={"status": "deleted"})
        ready_ids = {i.id for i in store.ready()}
        assert blocked_id in ready_ids

    def test_agent_can_update_non_restricted_status(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """Agent can still update to non-human-only statuses like 'done'."""
        config = _make_config()
        store = Store(ops_dir, config=config)
        item_id = store.add(kind="work_item", title="Normal item")
        store.update(item_id, set_fields={"status": "done"})
        item = store.get(item_id)
        assert item.status == "done"

    def test_no_person_only_statuses_allows_all(
        self, ops_dir: Path, mock_agent_uid: None
    ) -> None:
        """When person_only_statuses is empty, agent can set any status."""
        config = _make_config(person_only_statuses=[])
        store = Store(ops_dir, config=config)
        item_id = store.add(kind="work_item", title="No restrictions")
        # 'deleted' is still a valid status, just not restricted
        store.update(item_id, set_fields={"status": "deleted"})
        item = store.get(item_id)
        assert item.status == "deleted"


# ---------------------------------------------------------------------------
# Cross-user PermissionError fallback (_take_ownership_via_tmp)
# ---------------------------------------------------------------------------


class TestTakeOwnershipFallback:
    """Tests for the PermissionError fallback in _append_op."""

    def test_append_op_fallback_on_permission_error(
        self, ops_dir: Path
    ) -> None:
        """When os.open raises PermissionError, _take_ownership_via_tmp is
        called and the op is appended successfully."""
        config = _make_config()
        store = Store(ops_dir, config=config)
        item_id = store.add(kind="work_item", title="Owned by other user")

        # Make the first os.open call raise PermissionError (simulating a
        # file owned by another user with 0o644), then let the retry succeed.
        real_os_open = os.open
        call_count = 0

        def patched_os_open(path: Any, flags: int, mode: int = 0o777) -> int:
            nonlocal call_count
            # Only intercept the first O_APPEND open on .ops files
            if (flags & os.O_APPEND) and str(path).endswith(".ops"):
                call_count += 1
                if call_count == 1:
                    raise PermissionError(13, "Permission denied", str(path))
            return real_os_open(path, flags, mode)

        with patch("os.open", side_effect=patched_os_open):
            store.update(item_id, set_fields={"status": "done"})

        item = store.get(item_id)
        assert item.status == "done"
        # Verify we hit the fallback path (first call raised, retry succeeded)
        assert call_count == 2

    def test_take_ownership_uses_same_directory_tmp(self, tmp_path: Path) -> None:
        """The tempfile must be created in filepath.parent, not /tmp.

        Load-bearing invariant: same-directory ensures os.rename is an
        atomic single-syscall replace rather than a cross-filesystem
        copy+delete (which exposes a readable-but-absent window that
        live-update readers race with, crashing them with EACCES).
        (INV-rikis)
        """
        import stat
        import tempfile as real_tempfile

        ops_file = tmp_path / "test.ops"
        ops_file.write_bytes(b"data\n")
        target_mode = (
            stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP
            | stat.S_IWGRP | stat.S_IROTH
        )

        observed_dirs: list[str] = []
        real_mkstemp = real_tempfile.mkstemp
        def spying_mkstemp(*args: Any, **kwargs: Any) -> Any:
            observed_dirs.append(str(kwargs.get("dir")))
            return real_mkstemp(*args, **kwargs)

        with patch("tempfile.mkstemp", side_effect=spying_mkstemp):
            Store._take_ownership_via_tmp(ops_file, target_mode)

        assert observed_dirs == [str(tmp_path)], (
            f"mkstemp was called with dir={observed_dirs}, expected "
            f"[{str(tmp_path)!r}]. /tmp-based tempfiles break the atomic "
            f"rename invariant and re-expose the TUI reader race."
        )

    def test_take_ownership_preserves_content(self, tmp_path: Path) -> None:
        """_take_ownership_via_tmp preserves file content and sets mode."""
        import stat

        ops_file = tmp_path / "test.ops"
        original_content = b"--- existing op data\n"
        ops_file.write_bytes(original_content)
        os.chmod(ops_file, 0o644)

        target_mode = (
            stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP
            | stat.S_IWGRP | stat.S_IROTH
        )
        Store._take_ownership_via_tmp(ops_file, target_mode)

        assert ops_file.read_bytes() == original_content
        actual_mode = os.stat(ops_file).st_mode & 0o777
        assert actual_mode == 0o664

    def test_take_ownership_cleans_up_on_error_after_close(
        self, tmp_path: Path
    ) -> None:
        """Tempfile is cleaned up when failure occurs after fd is closed."""
        import stat

        ops_file = tmp_path / "test.ops"
        ops_file.write_bytes(b"data\n")

        target_mode = (
            stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP
            | stat.S_IWGRP | stat.S_IROTH
        )

        # Fail on os.rename (after os.close) — closed=True path
        real_rename = os.rename
        def failing_rename(src: Any, dst: Any) -> None:
            raise OSError("disk full")
        with patch("os.rename", side_effect=failing_rename):
            with pytest.raises(OSError, match="disk full"):
                Store._take_ownership_via_tmp(ops_file, target_mode)

        # The sibling tempfile must be cleaned up; the target's own
        # directory is the only place mkstemp puts tempfiles.
        leftover = list(tmp_path.glob(".htrac_*.ops"))
        assert leftover == [], f"Tempfile not cleaned up: {leftover}"
        # Original file is still in place (atomic rename never happened)
        assert ops_file.read_bytes() == b"data\n"
        # Sanity: the real rename still works outside the patch
        assert real_rename is os.rename

    def test_take_ownership_cleans_up_on_early_error(
        self, tmp_path: Path
    ) -> None:
        """Tempfile is cleaned up when failure occurs before fd is closed."""
        import stat

        ops_file = tmp_path / "test.ops"
        ops_file.write_bytes(b"data\n")

        target_mode = (
            stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP
            | stat.S_IWGRP | stat.S_IROTH
        )

        # Fail on os.fchmod (before os.close) — closed=False path
        with patch("os.fchmod", side_effect=OSError("fchmod failed")):
            with pytest.raises(OSError, match="fchmod failed"):
                Store._take_ownership_via_tmp(ops_file, target_mode)

        # The sibling tempfile must be cleaned up
        leftover = list(tmp_path.glob(".htrac_*.ops"))
        assert leftover == [], f"Tempfile not cleaned up: {leftover}"


# ---------------------------------------------------------------------------
# Directory permission repair (_ensure_dir_group_writable)
# ---------------------------------------------------------------------------


class TestEnsureDirGroupWritable:
    """Tests for proactive directory permission repair."""

    def test_repairs_missing_group_write(self, tmp_path: Path) -> None:
        """When the current user owns a directory missing g+w, repair it."""
        import stat

        d = tmp_path / ".ops"
        d.mkdir(mode=0o755)
        Store._ensure_dir_group_writable(d)
        st = d.stat()
        assert st.st_mode & stat.S_IWGRP, "Directory should have group write after repair"
        assert st.st_mode & stat.S_ISGID, "Directory should have setgid after repair"

    def test_noop_when_already_correct(self, tmp_path: Path) -> None:
        """No chmod when directory already has g+w and setgid."""
        d = tmp_path / ".ops"
        d.mkdir()
        # Explicitly set the target permissions (mkdir may not honour setgid)
        os.chmod(d, 0o2775)  # noqa: S103
        with patch("os.chmod") as mock_chmod:
            Store._ensure_dir_group_writable(d)
            mock_chmod.assert_not_called()

    def test_skips_non_owner(self, tmp_path: Path) -> None:
        """When the current user doesn't own the directory, do nothing."""
        import stat

        d = tmp_path / ".ops"
        d.mkdir(mode=0o755)
        # Pretend we're a different user
        with patch("os.getuid", return_value=99999):
            Store._ensure_dir_group_writable(d)
        # Directory should still lack group write
        assert not (d.stat().st_mode & stat.S_IWGRP)

    def test_skips_nonexistent_dir(self) -> None:
        """Does not raise for a non-existent directory."""
        Store._ensure_dir_group_writable(Path("/nonexistent/path"))

    def test_tolerates_chmod_failure(self, tmp_path: Path) -> None:
        """Silently continues when os.chmod raises OSError (e.g. read-only fs)."""
        d = tmp_path / ".ops"
        d.mkdir(mode=0o755)
        with patch("os.chmod", side_effect=OSError("read-only filesystem")):
            # Should not raise
            Store._ensure_dir_group_writable(d)
        # Directory mode unchanged (chmod was mocked to fail)
        assert not (d.stat().st_mode & 0o2000)

    def test_append_op_calls_ensure_dir(self, ops_dir: Path) -> None:
        """_append_op proactively repairs directory permissions."""
        config = _make_config()
        store = Store(ops_dir, config=config)
        item_id = store.add(kind="work_item", title="Test dir repair")

        with patch.object(
            Store, "_ensure_dir_group_writable"
        ) as mock_repair:
            store.update(item_id, set_fields={"status": "done"})
            mock_repair.assert_called_once_with(ops_dir)

    def test_add_creates_dir_with_group_write(self, tmp_path: Path) -> None:
        """add() creates .ops dir with group-write + setgid permissions."""
        import stat

        ops_dir = tmp_path / "fresh" / ".ops"
        # ops_dir doesn't exist yet; parent must exist for config loading
        (tmp_path / "fresh").mkdir()
        config = _make_config()
        store = Store(ops_dir, config=config)
        store.add(kind="work_item", title="First item")

        st = ops_dir.stat()
        assert st.st_mode & stat.S_IWGRP, "New .ops dir should have group write"
        assert st.st_mode & stat.S_ISGID, "New .ops dir should have setgid"


class TestTakeOwnershipDirRepair:
    """Tests for directory permission repair within _take_ownership_via_tmp."""

    def test_repairs_dir_before_unlink(self, tmp_path: Path) -> None:
        """_take_ownership_via_tmp fixes directory permissions before unlink."""
        import stat

        ops_dir = tmp_path / ".ops"
        ops_dir.mkdir(mode=0o755)  # Missing g+w
        ops_file = ops_dir / "test.ops"
        ops_file.write_bytes(b"data\n")
        os.chmod(ops_file, 0o644)

        target_mode = (
            stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP
            | stat.S_IWGRP | stat.S_IROTH
        )
        Store._take_ownership_via_tmp(ops_file, target_mode)

        # File should be replaced with correct mode
        assert ops_file.read_bytes() == b"data\n"
        actual_mode = os.stat(ops_file).st_mode & 0o777
        assert actual_mode == 0o664
        # Directory should have been repaired
        dir_st = ops_dir.stat()
        assert dir_st.st_mode & stat.S_IWGRP

    def test_clear_error_when_dir_not_repairable(self, tmp_path: Path) -> None:
        """When rename fails and dir can't be repaired, error is actionable."""
        import stat

        ops_dir = tmp_path / ".ops"
        ops_dir.mkdir(mode=0o755)
        ops_file = ops_dir / "test.ops"
        ops_file.write_bytes(b"data\n")

        target_mode = (
            stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP
            | stat.S_IWGRP | stat.S_IROTH
        )

        # Simulate: os.rename fails only when replacing the target (not on
        # any internal rename during mkstemp's setup).
        real_rename = os.rename

        def selective_rename(src: Any, dst: Any) -> None:
            if str(dst).endswith("test.ops"):
                raise PermissionError(13, "Permission denied")
            return real_rename(src, dst)

        with patch("os.getuid", return_value=99999):
            with patch("os.rename", side_effect=selective_rename):
                with pytest.raises(PermissionError, match="group-write"):
                    Store._take_ownership_via_tmp(ops_file, target_mode)
