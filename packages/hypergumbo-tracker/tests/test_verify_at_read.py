# SPDX-License-Identifier: MPL-2.0
"""Ops are checked when items are read (ADR-0066 decisions 5 and 8).

Real ``ssh-keygen`` keys from ``test_signing.Keys``. The trackers are
built with ``signing.mode`` ``warn`` or ``enforce`` and the anchors in
``.agent/tracker/allowed_signers``; an op is then forged by writing it
into the item's file, as an account that can write the repository could.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from test_signing import Keys, _signing_tracker, _use_key

from hypergumbo_tracker import signing
from hypergumbo_tracker.models import Tier
from hypergumbo_tracker.signing import OpGate, TrustRoot, VerifiedCache
from hypergumbo_tracker.store import (
    CorruptFileError,
    RejectedCreateError,
    _parse_ops_file,
    _serialize_op,
    compile_ops,
)
from hypergumbo_tracker.trackerset import TrackerSet


@pytest.fixture(scope="module")
def keys(tmp_path_factory: pytest.TempPathFactory) -> Keys:
    k = Keys(tmp_path_factory.mktemp("keys"))
    k.certify("test_agent", "agent:test_agent")
    return k


@pytest.fixture()
def unprotected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hypergumbo_tracker import protected_config

    monkeypatch.setattr(protected_config, "PROTECTED_ROOT", tmp_path / "absent")


@pytest.fixture()
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The user's state directory, where the verified-ops cache lives."""
    d = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(d))
    return d


def _agent_key(keys: Keys) -> signing.SigningKey:
    return signing.SigningKey(keys.d / "test_agent-cert.pub")


def _tracker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, keys: Keys, mode: str,
) -> TrackerSet:
    _use_key(monkeypatch, tmp_path, _agent_key(keys))
    return TrackerSet(_signing_tracker(tmp_path, mode, keys))


def _forge(ts: TrackerSet, item_id: str, **op: Any) -> None:
    """Append an unsigned op to the item's file by hand."""
    path = ts.workspace.item_path(item_id)
    base = {"at": "2026-12-14T01:00:00Z", "by": "human", "actor": "jgstern",
            "clock": 99, "nonce": "f0rg"}
    path.write_text(path.read_text() + _serialize_op({**base, **op}))


_FORGED_PRIORITY = {"op": "update", "set": {"priority": 0}}


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


class TestGate:
    def _op(self, keys: Keys, **over: Any) -> dict[str, Any]:
        op = {"op": "update", "at": "2026-12-14T00:00:00Z", "by": "agent",
              "actor": "test_agent", "clock": 2, "nonce": "n1", "set": {"priority": 1}}
        op.update(over)
        op["sig"] = signing.sign_op("WI-a", op, _agent_key(keys))
        return op

    def test_check_and_cache(self, keys: Keys, tmp_path: Path,
                             monkeypatch: pytest.MonkeyPatch) -> None:
        cache = VerifiedCache(tmp_path / "v" / "verified_ops")
        gate = OpGate("enforce", ("sshsig",), keys.trust, "", cache)
        op = self._op(keys)
        assert gate.check("WI-a", op) is None
        assert len((tmp_path / "v" / "verified_ops").read_text().split()) == 1
        # A second gate over the same file trusts the cached verdict: no
        # ssh-keygen is run.
        monkeypatch.setattr(signing, "verify_op", lambda *a, **k: pytest.fail("ran"))
        again = OpGate("enforce", ("sshsig",), keys.trust, "",
                       VerifiedCache(tmp_path / "v" / "verified_ops"))
        assert again.check("WI-a", op) is None

    def test_a_changed_anchor_misses_the_cache(self, keys: Keys, tmp_path: Path) -> None:
        cache = VerifiedCache(tmp_path / "verified_ops")
        op = self._op(keys)
        OpGate("enforce", ("sshsig",), keys.trust, "", cache).check("WI-a", op)
        other = tmp_path / "allowed_signers"
        other.write_text(keys.trust.allowed_signers.read_text() + "# another\n")
        gate = OpGate("enforce", ("sshsig",), TrustRoot(other), "",
                      VerifiedCache(tmp_path / "verified_ops"))
        assert gate.fingerprint != OpGate(
            "enforce", ("sshsig",), keys.trust, "", cache).fingerprint
        calls = []
        real = signing.verify_op

        def counting(*a: Any, **k: Any) -> Any:
            calls.append(1)
            return real(*a, **k)

        signing.verify_op, saved = counting, signing.verify_op
        try:
            assert gate.check("WI-a", op) is None
        finally:
            signing.verify_op = saved
        assert calls == [1]

    def test_the_revocation_list_is_in_the_fingerprint(
        self, keys: Keys, tmp_path: Path,
    ) -> None:
        krl = tmp_path / "revoked.krl"
        krl.write_bytes(b"one")
        with_krl = OpGate("warn", ("sshsig",), TrustRoot(keys.trust.allowed_signers, krl),
                          "", VerifiedCache(None))
        without = OpGate("warn", ("sshsig",), keys.trust, "", VerifiedCache(None))
        assert with_krl.fingerprint != without.fingerprint
        krl.write_bytes(b"two")
        changed = OpGate("warn", ("sshsig",), TrustRoot(keys.trust.allowed_signers, krl),
                         "", VerifiedCache(None))
        assert changed.fingerprint != with_krl.fingerprint

    def test_failures(self, keys: Keys, tmp_path: Path) -> None:
        gate = OpGate("warn", ("sshsig",), keys.trust, "", VerifiedCache(None))
        assert gate.check("WI-a", {"op": "update"}) == "unsigned"
        forged = self._op(keys, by="human")
        assert gate.check("WI-a", {**forged}) == (
            "signature does not verify for person:test_agent"
        )
        # Failures are not cached.
        assert gate.cache._loaded() == set()

    def test_no_trust_fails_every_op(self) -> None:
        gate = OpGate("enforce", ("sshsig",), None, "no anchors", VerifiedCache(None))
        assert gate.check("WI-a", {"op": "update", "sig": "sshsig:x"}) == "no anchors"
        assert gate.fingerprint == OpGate(
            "enforce", ("sshsig",), None, "no anchors", VerifiedCache(None)).fingerprint

    def test_screen(self, keys: Keys) -> None:
        good = self._op(keys)
        bad = {"op": "update", "at": "t", "actor": "x", "nonce": "b"}
        for mode, applied in (("warn", [good, bad]), ("enforce", [good])):
            gate = OpGate(mode, ("sshsig",), keys.trust, "", VerifiedCache(None))
            ops, rejected = gate.screen("WI-a", [good, bad])
            assert ops == applied
            assert rejected == [{"op": "update", "at": "t", "actor": "x",
                                 "nonce": "b", "reason": "unsigned"}]

    def test_an_unusable_cache_file_means_verify_again(self, tmp_path: Path) -> None:
        blocked = tmp_path / "file"
        blocked.write_text("")
        cache = VerifiedCache(blocked / "verified_ops")  # parent is a file
        cache.add("k")
        assert "k" in cache
        assert "k" not in VerifiedCache(blocked / "verified_ops")

    def test_build(self, keys: Keys, tmp_path: Path, unprotected: None) -> None:
        root = _signing_tracker(tmp_path, "warn")
        assert signing.build_gate("off", ["sshsig"], root) is None
        gate = signing.build_gate("warn", ["sshsig"], root)
        assert gate is not None and gate.trust is None
        assert gate.problem.startswith("no anchors to verify against")
        (root / "tracker" / "allowed_signers").write_text(
            keys.trust.allowed_signers.read_text())
        (root / "tracker" / signing.KRL).write_text("not signed")
        refused = signing.build_gate("enforce", ["sshsig"], root)
        assert refused is not None and "has no signature" in refused.problem
        (root / "tracker" / signing.KRL).unlink()
        gate = signing.build_gate("enforce", ["sshsig"], root)
        assert gate is not None and gate.trust is not None and gate.problem == ""

    def test_cache_path(self, tmp_path: Path) -> None:
        path = signing.verified_cache_path(tmp_path, {"XDG_STATE_HOME": str(tmp_path / "s")})
        assert path.name == "verified_ops"
        assert path.parent.parent == tmp_path / "s" / "hypergumbo-tracker"


# ---------------------------------------------------------------------------
# compile_ops with a gate
# ---------------------------------------------------------------------------


class TestCompile:
    def _gate(self, mode: str) -> OpGate:
        return OpGate(mode, ("sshsig",), None, "no anchors", VerifiedCache(None))

    def _create(self) -> dict[str, Any]:
        return {"op": "create", "at": "2026-12-14T00:00:00Z", "by": "agent",
                "actor": "a", "clock": 1, "nonce": "c",
                "data": {"kind": "work_item", "title": "T", "status": "todo_hard",
                         "priority": 2}}

    def test_warn_applies_and_reports(self) -> None:
        item = compile_ops([self._create()], "WI-a", gate=self._gate("warn"))
        assert item.title == "T"
        assert [r["op"] for r in item.rejected_ops] == ["create"]

    def test_enforce_refuses_an_item_whose_create_fails(self) -> None:
        with pytest.raises(RejectedCreateError, match=r"create op rejected.*no anchors"):
            compile_ops([self._create()], "WI-a", gate=self._gate("enforce"))
        assert issubclass(RejectedCreateError, CorruptFileError)

    def test_local_ops_pass_the_gate(self) -> None:
        """Edit-mode ops from the clone's own log are not screened."""
        local = {"op": "edit-mode-on", "at": "2026-12-14T00:00:00Z", "by": "human",
                 "actor": "p", "clock": 1, "nonce": "e"}
        item = compile_ops([self._create()], "WI-a", gate=self._gate("warn"),
                           local_ops=[local])
        assert [r["op"] for r in item.rejected_ops] == ["create"]


# ---------------------------------------------------------------------------
# End to end: a forged op in the file
# ---------------------------------------------------------------------------


class TestForgedOps:
    def test_enforce_does_not_apply_it(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None, unprotected: None, state: Path,
    ) -> None:
        ts = _tracker(tmp_path, monkeypatch, keys, "enforce")
        item_id = ts.add("work_item", "Target", tier=Tier.WORKSPACE)
        _forge(ts, item_id, **_FORGED_PRIORITY)
        item = TrackerSet(ts._tracker_root).get(item_id)
        assert item.priority == 2
        assert [(r["op"], r["reason"]) for r in item.rejected_ops] == [("update", "unsigned")]
        # The verified ops were cached for the next read.
        assert (next(state.rglob("verified_ops"))).read_text().strip()

    def test_warn_applies_it_and_reports_it(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None, unprotected: None, state: Path,
    ) -> None:
        ts = _tracker(tmp_path, monkeypatch, keys, "warn")
        item_id = ts.add("work_item", "Target", tier=Tier.WORKSPACE)
        _forge(ts, item_id, **_FORGED_PRIORITY)
        item = TrackerSet(ts._tracker_root).get(item_id)
        assert item.priority == 0
        assert len(item.rejected_ops) == 1

    def test_a_forged_edit_mode_op_in_the_item_file_is_screened(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None, unprotected: None, state: Path,
    ) -> None:
        ts = _tracker(tmp_path, monkeypatch, keys, "enforce")
        item_id = ts.add("work_item", "Target", tier=Tier.WORKSPACE)
        _forge(ts, item_id, op="edit-mode-on", ttl_seconds=1800, cap_max=500)
        item = TrackerSet(ts._tracker_root).get(item_id)
        assert [r["op"] for r in item.rejected_ops] == ["edit-mode-on"]

    @pytest.mark.parametrize("mode", ["enforce", "warn"])
    def test_a_write_side_check_does_not_see_it(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None, unprotected: None, state: Path, mode: str,
    ) -> None:
        """A forged unlock does not let the agent write a locked field under
        enforce; under warn it is applied, so the same write goes through."""
        from hypergumbo_tracker.store import LockedFieldError

        ts = _tracker(tmp_path, monkeypatch, keys, mode)
        item_id = ts.add("work_item", "Locked", tier=Tier.WORKSPACE)
        path = ts.workspace.item_path(item_id)
        # A person's lock, signed by a person, then a forged unlock.
        alice = {"op": "lock", "at": "2026-12-14T00:30:00Z", "by": "human",
                 "actor": "alice", "clock": 5, "nonce": "l0ck", "lock": ["priority"]}
        written = _parse_ops_file(_write_tmp(tmp_path, _serialize_op(alice)))[0]
        alice["sig"] = signing.sign_op(item_id, written, keys.alice)
        path.write_text(path.read_text() + _serialize_op(alice))
        _forge(ts, item_id, op="unlock", unlock=["priority"])
        fresh = TrackerSet(ts._tracker_root)
        if mode == "enforce":
            with pytest.raises(LockedFieldError):
                fresh.update(item_id, set_fields={"priority": 1})
        else:
            fresh.update(item_id, set_fields={"priority": 1})
            assert fresh.get(item_id).priority == 1

    def test_a_rejected_create_is_reported_by_validate(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None, unprotected: None, state: Path,
    ) -> None:
        from hypergumbo_tracker.validation import validate_all

        ts = _tracker(tmp_path, monkeypatch, keys, "enforce")
        item_id = ts.add("work_item", "Real", tier=Tier.WORKSPACE)
        _forge(ts, item_id, **_FORGED_PRIORITY)
        forged = ts.workspace.item_path(item_id).with_name(".WI-forged.ops")
        forged.write_text(_serialize_op({
            "op": "create", "at": "t", "by": "human", "actor": "jgstern",
            "clock": 1, "nonce": "c", "data": {"kind": "work_item", "title": "F",
                                               "status": "todo_hard", "priority": 2}}))
        result = validate_all(ts._tracker_root)
        assert f"{item_id}: update op by jgstern at 2026-12-14T01:00:00Z (nonce f0rg): " \
            "unsigned; not applied" in result.errors
        assert any(e.startswith("WI-forged: create op rejected") for e in result.errors)

    def test_validate_warns_under_warn(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None, unprotected: None, state: Path,
    ) -> None:
        from hypergumbo_tracker.validation import validate_all

        ts = _tracker(tmp_path, monkeypatch, keys, "warn")
        item_id = ts.add("work_item", "Real", tier=Tier.WORKSPACE)
        _forge(ts, item_id, **_FORGED_PRIORITY)
        result = validate_all(ts._tracker_root)
        assert any(w.endswith("unsigned; applied (signing.mode warn)") for w in result.warnings)
        assert result.ok


def _write_tmp(tmp_path: Path, text: str) -> Path:
    p = tmp_path / "one.ops"
    p.write_text(text)
    return p


# ---------------------------------------------------------------------------
# Where a reader sees it
# ---------------------------------------------------------------------------


class TestReported:
    def _forged_tracker(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> tuple[TrackerSet, str]:
        ts = _tracker(tmp_path, monkeypatch, keys, "warn")
        item_id = ts.add("work_item", "Target", tier=Tier.WORKSPACE)
        _forge(ts, item_id, **_FORGED_PRIORITY)
        return TrackerSet(ts._tracker_root), item_id

    def test_show(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture, mock_agent_uid: None, unprotected: None,
        state: Path,
    ) -> None:
        from hypergumbo_tracker.cli import main

        ts, item_id = self._forged_tracker(keys, tmp_path, monkeypatch)
        root = str(ts._tracker_root)
        with pytest.raises(SystemExit):
            main(["--tracker-root", root, "show", item_id])
        out = capsys.readouterr().out
        assert "*** 1 OP(S) FAILED THEIR SIGNATURE" in out
        assert "update by jgstern at 2026-12-14T01:00:00Z (nonce f0rg): unsigned" in out
        with pytest.raises(SystemExit):
            main(["--tracker-root", root, "--json", "show", item_id])
        data = json.loads(capsys.readouterr().out)
        assert data["rejected_ops"][0]["reason"] == "unsigned"

    def test_the_cache_keeps_it(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None, unprotected: None, state: Path,
    ) -> None:
        from hypergumbo_tracker.cache import Cache

        ts, item_id = self._forged_tracker(keys, tmp_path, monkeypatch)
        cache = Cache(ts.workspace, tmp_path / "ws.db", Tier.WORKSPACE)
        first = ts.workspace._compile_all_cached(cache)
        again = ts.workspace._compile_all_cached(cache)  # from the rows
        assert first[0].rejected_ops == again[0].rejected_ops != []

    def test_stop_hook(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None, unprotected: None, state: Path,
    ) -> None:
        from hypergumbo_tracker import stop_hook

        ts = _tracker(tmp_path, monkeypatch, keys, "warn")
        ids = [ts.add("work_item", f"Item {n}", tier=Tier.WORKSPACE, priority=3)
               for n in range(12)]
        for item_id in ids:
            _forge(ts, item_id, op="update", set={"title": "x"})
        path = stop_hook.generate_guidance(ts._tracker_root, guidance_dir=tmp_path / "guidance")
        text = Path(path).read_text()
        assert "- Items with ops that failed their signature: 12" in text
        assert "## Ops That Failed Their Signature (a person must look)" in text
        assert "- ... and 2 more" in text
        assert "1 op(s): unsigned" in text


# ---------------------------------------------------------------------------
# The read cache
# ---------------------------------------------------------------------------


class TestReadCache:
    def test_every_discussion_field_survives_a_round_trip(
        self, tmp_path: Path, mock_agent_uid: None,
    ) -> None:
        """The row mapping is the dataclass's own: nonce, tombstone, edit
        history and for are kept (they were dropped before)."""
        import dataclasses

        from hypergumbo_tracker.cache import Cache
        from hypergumbo_tracker.models import DiscussionEntry

        ts = TrackerSet(_signing_tracker(tmp_path, "off"))
        item_id = ts.add("work_item", "Talk", tier=Tier.WORKSPACE)
        ts.discuss(item_id, "hello")
        cache = Cache(ts.workspace, tmp_path / "ws.db", Tier.WORKSPACE)
        compiled = ts.workspace._compile_all_cached(cache)[0]
        entry = dataclasses.replace(
            compiled.discussion[0], is_tombstoned=True, edit_history=["old"],
            principal="alice",
        )
        compiled.discussion = [entry]
        path = ts.workspace.item_path(item_id)
        cache.upsert(item_id, compiled, path.stat().st_mtime, path.stat().st_size)
        back = cache.get_compiled(item_id)
        assert back is not None
        assert back.discussion == [entry]
        assert {f.name for f in dataclasses.fields(DiscussionEntry)} <= set(
            dataclasses.asdict(back.discussion[0]))

    def test_an_older_schema_is_rebuilt(self, tmp_path: Path, mock_agent_uid: None) -> None:
        from hypergumbo_tracker.cache import Cache

        db = tmp_path / "ws.db"
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE items (id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO items VALUES ('stale')")
        conn.commit()
        conn.close()
        ts = TrackerSet(_signing_tracker(tmp_path, "off"))
        cache = Cache(ts.workspace, db, Tier.WORKSPACE)
        assert cache.get_all() == []
        conn = sqlite3.connect(db)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
        conn.close()

    def test_a_changed_gate_clears_the_rows(
        self, keys: Keys, tmp_path: Path, mock_agent_uid: None, unprotected: None,
        state: Path,
    ) -> None:
        from hypergumbo_tracker.cache import Cache

        root = _signing_tracker(tmp_path, "off")
        ts = TrackerSet(root)
        ts.add("work_item", "Cached", tier=Tier.WORKSPACE)
        db = tmp_path / "ws.db"
        ts.workspace._compile_all_cached(Cache(ts.workspace, db, Tier.WORKSPACE))
        assert len(Cache(ts.workspace, db, Tier.WORKSPACE).get_all()) == 1
        ts.workspace.gate = OpGate("warn", ("sshsig",), keys.trust, "",
                                   VerifiedCache(None))
        assert Cache(ts.workspace, db, Tier.WORKSPACE).get_all() == []


def test_priority_trend_screens_the_ops(
    keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture, mock_agent_uid: None, unprotected: None,
    state: Path,
) -> None:
    """Under enforce a forged priority change is not in the history."""
    from hypergumbo_tracker.cli import main

    ts = _tracker(tmp_path, monkeypatch, keys, "enforce")
    item_id = ts.add("work_item", "Trend", tier=Tier.WORKSPACE)
    _forge(ts, item_id, **_FORGED_PRIORITY)
    with pytest.raises(SystemExit):
        main(["--tracker-root", str(ts._tracker_root), "priority-trend", "--csv"])
    rows = capsys.readouterr().out.strip().splitlines()
    assert rows[0] == "day,open,mean_priority"
    assert {float(r.split(",")[2]) for r in rows[1:]} == {2.0}


def test_the_tui_marks_it() -> None:
    from hypergumbo_tracker.models import CompiledItem
    from hypergumbo_tracker.tui import _format_detail_lines, _warning_mark

    clean = CompiledItem(id="WI-a", kind="work_item", title="T", status="todo_hard")
    failed = CompiledItem(id="WI-b", kind="work_item", title="T", status="todo_hard",
                          rejected_ops=[{"op": "update", "reason": "unsigned"}])
    conflict = CompiledItem(id="WI-c", kind="work_item", title="T", status="todo_hard",
                            cross_tier_conflict=True)
    assert [_warning_mark(i) for i in (clean, failed, conflict)] == ["", "\u26a0", "\u26a0"]
    for tier in ("compact", "standard", "wide"):
        assert any("Signature failures:" in line
                   for line in _format_detail_lines(failed, tier))
        assert not any("Signature failures:" in line
                       for line in _format_detail_lines(clean, tier))
