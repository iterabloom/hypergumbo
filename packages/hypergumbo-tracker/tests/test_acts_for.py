# SPDX-License-Identifier: MPL-2.0
"""An agent op records the person it acts for (ADR-0067 decision 3).

``actor_resolution.acts_for`` maps agent account -> person, many to one, and
only the host-protected config may set it: an account must not choose whom it
speaks for. Every writer of a new op stamps ``for`` through
``store.stamp_principal``; ops without it (all older ones, and any written
where root has set no mapping) read "for: not recorded". Nothing is rewritten.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from hypergumbo_tracker import protected_config
from hypergumbo_tracker.cli import _format_item_full
from hypergumbo_tracker.models import (
    ACTS_FOR_NOTICE,
    ConfigValidationError,
    _parse_acts_for,
    author_label,
    load_config,
)
from hypergumbo_tracker.store import Store, _parse_ops_file, stamp_principal

ACTS_FOR = {"test_agent": "jgstern"}


def _config(**overrides):
    from helpers import make_test_config

    return make_test_config(**overrides)


class TestParse:
    def test_a_mapping_of_agent_to_person(self) -> None:
        assert _parse_acts_for(
            {"a_agent": "alice", "b_agent": "alice"}, ["*_agent"],
        ) == {"a_agent": "alice", "b_agent": "alice"}

    def test_one_agent_for_several_persons_is_refused(self) -> None:
        with pytest.raises(ConfigValidationError, match="must map to one person"):
            _parse_acts_for({"a_agent": ["alice", "bob"]}, ["*_agent"])

    def test_an_empty_person_is_refused(self) -> None:
        with pytest.raises(ConfigValidationError, match="must map to one person"):
            _parse_acts_for({"a_agent": ""}, ["*_agent"])

    def test_a_key_that_is_not_an_agent_is_refused(self) -> None:
        with pytest.raises(ConfigValidationError, match="is not an agent account"):
            _parse_acts_for({"alice": "bob"}, ["*_agent"])

    def test_an_agent_acting_for_an_agent_is_refused(self) -> None:
        with pytest.raises(ConfigValidationError, match="which is an agent account"):
            _parse_acts_for({"a_agent": "b_agent"}, ["*_agent"])

    def test_not_a_mapping_is_refused(self) -> None:
        with pytest.raises(ConfigValidationError, match="must be a mapping"):
            _parse_acts_for(["a_agent"], ["*_agent"])


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    (repo / ".agent" / "tracker").mkdir(parents=True)
    return repo


def _config_text() -> str:
    from helpers import make_test_config_dict

    raw = make_test_config_dict()
    raw["actor_resolution"]["acts_for"] = dict(ACTS_FOR)
    return yaml.safe_dump(raw)


class TestOnlyTheProtectedConfigSetsIt:
    def test_an_in_repo_config_is_dropped_with_a_notice(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(protected_config, "PROTECTED_ROOT", tmp_path / "absent")
        repo = _repo(tmp_path)
        (repo / ".agent" / "tracker" / "config.yaml").write_text(_config_text())
        config = load_config(repo / ".agent" / "tracker")
        assert config.acts_for == {}
        assert ACTS_FOR_NOTICE in config.notices

    def test_the_protected_config_sets_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        root = tmp_path / "etc-hypergumbo-tracker"
        root.mkdir()
        monkeypatch.setattr(protected_config, "PROTECTED_ROOT", root)
        repo = _repo(tmp_path)
        target = root / protected_config.legible_repo_id(repo) / "config.yaml"
        target.parent.mkdir(parents=True)
        target.write_text(_config_text())
        config = load_config(repo / ".agent" / "tracker")
        assert config.acts_for == ACTS_FOR
        assert ACTS_FOR_NOTICE not in config.notices


class TestStamp:
    def test_an_agent_op_gets_its_person(self) -> None:
        op = {"by": "agent", "actor": "test_agent"}
        stamp_principal(op, ACTS_FOR)
        assert op["for"] == "jgstern"

    def test_a_persons_op_gets_none(self) -> None:
        op = {"by": "human", "actor": "test_agent"}
        stamp_principal(op, ACTS_FOR)
        assert "for" not in op

    def test_an_unmapped_agent_gets_none(self) -> None:
        op = {"by": "agent", "actor": "other_agent"}
        stamp_principal(op, ACTS_FOR)
        assert "for" not in op

    def test_an_op_that_says_whom_it_is_for_keeps_it(self) -> None:
        op = {"by": "agent", "actor": "test_agent", "for": "someone"}
        stamp_principal(op, ACTS_FOR)
        assert op["for"] == "someone"


class TestEveryWriterStampsIt:
    def test_create_and_append(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_config(acts_for=dict(ACTS_FOR)))
        item_id = store.add(
            kind="invariant", title="T",
            fields={"statement": "s", "root_cause": "r"},
        )
        store.discuss(item_id, "for my person")
        ops = _parse_ops_file(store.item_path(item_id))
        assert [op.get("for") for op in ops] == ["jgstern", "jgstern"]
        entry = store.get(item_id).discussion[0]
        assert entry.principal == "jgstern"
        text = store.item_path(item_id).read_text()
        # The field sits with the other author fields, before the clock.
        assert text.index("for: jgstern") < text.index("clock:")

    def test_no_mapping_writes_no_field(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_config())
        item_id = store.add(
            kind="invariant", title="T",
            fields={"statement": "s", "root_cause": "r"},
        )
        store.discuss(item_id, "unrecorded")
        assert all("for" not in op for op in _parse_ops_file(store.item_path(item_id)))
        assert store.get(item_id).discussion[0].principal == ""

    def test_a_persons_ops_carry_no_field(
        self, ops_dir: Path, mock_human_uid: None,
    ) -> None:
        store = Store(ops_dir, config=_config(acts_for=dict(ACTS_FOR)))
        item_id = store.add(
            kind="invariant", title="T",
            fields={"statement": "s", "root_cause": "r"},
        )
        store.discuss(item_id, "mine")
        assert all("for" not in op for op in _parse_ops_file(store.item_path(item_id)))


class TestReading:
    def test_a_for_on_a_persons_op_or_not_a_name_is_not_read(self) -> None:
        from hypergumbo_tracker.store import _principal_of

        assert _principal_of({"by": "human", "for": "x"}) == ""
        assert _principal_of({"by": "agent", "for": ["a", "b"]}) == ""
        assert _principal_of({"by": "agent", "for": "alice"}) == "alice"
        assert _principal_of({"by": "agent"}) == ""

    def test_author_label(self) -> None:
        assert author_label("human", "alice") == "alice (person)"
        assert author_label("agent", "a_agent", "alice") == "a_agent for alice (agent)"
        assert author_label("agent", "a_agent") == "a_agent (agent; for: not recorded)"

    def test_show(self, ops_dir: Path, mock_agent_uid: None) -> None:
        store = Store(ops_dir, config=_config(acts_for=dict(ACTS_FOR)))
        item_id = store.add(
            kind="invariant", title="T",
            fields={"statement": "s", "root_cause": "r"},
        )
        store.discuss(item_id, "hello")
        out = _format_item_full(store.get(item_id))
        assert "test_agent for jgstern (agent): hello" in out


class TestRewritingKeepsFields:
    """Ops are rewritten when items move or reconcile between tiers; a field
    this release does not know (one a later release adds) must survive."""

    def test_unknown_top_level_fields_survive_a_rewrite(self) -> None:
        from hypergumbo_tracker.store import _serialize_op

        op = {
            "op": "discuss", "at": "2026-01-01T00:00:00Z", "by": "agent",
            "actor": "a_agent", "for": "alice", "clock": 3, "nonce": "ab12",
            "message": "m", "sig": "ssh-ed25519:AAAA", "future": 7,
        }
        text = _serialize_op(op)
        back = yaml.safe_load(text.replace("  # ab12", ""))[0]
        assert back == op

    def test_reconcile_keeps_for(self, ops_dir: Path, mock_agent_uid: None) -> None:
        from hypergumbo_tracker.store import _serialize_op

        op = {"op": "discuss", "at": "t", "by": "agent", "actor": "a_agent",
              "for": "alice", "clock": 1, "nonce": "n1", "message": "x"}
        path = ops_dir / ".WI-x.ops"
        path.write_text(_serialize_op(op))
        assert _parse_ops_file(path)[0]["for"] == "alice"
