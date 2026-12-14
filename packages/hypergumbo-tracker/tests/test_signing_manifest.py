# SPDX-License-Identifier: MPL-2.0
"""Manifests: a person vouches for the ops written before signing (ADR-0066
decision 9), so they stay readable under ``enforce`` while an unsigned op
written after the manifest does not.

Real ``ssh-keygen`` keys (``test_signing.Keys``). The "old" ops are written
with ``signing.mode: off``; the config is then switched to ``enforce``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import make_test_config_dict
from test_signing import Keys, _signing_tracker, _use_key

from hypergumbo_tracker import signing
from hypergumbo_tracker.models import Tier
from hypergumbo_tracker.signing import OpGate, TrustRoot, VerifiedCache
from hypergumbo_tracker.store import _serialize_op
from hypergumbo_tracker.trackerset import TrackerSet

_AT = "2026-12-14T09:00:00Z"


@pytest.fixture(scope="module")
def keys(tmp_path_factory: pytest.TempPathFactory) -> Keys:
    k = Keys(tmp_path_factory.mktemp("keys"))
    k.certify("jgstern", "person:jgstern")
    k.certify("test_agent", "agent:test_agent")
    return k


@pytest.fixture(autouse=True)
def unprotected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hypergumbo_tracker import protected_config

    monkeypatch.setattr(protected_config, "PROTECTED_ROOT", tmp_path / "absent")


def _key(keys: Keys, name: str) -> signing.SigningKey:
    return signing.SigningKey(keys.d / f"{name}-cert.pub")


def _set_mode(root: Path, mode: str) -> None:
    text = yaml.safe_dump(make_test_config_dict(signing={"mode": mode}))
    (root / "tracker" / "config.yaml").write_text(text)
    (root / "tracker-workspace" / "config.yaml").write_text(text)


def _old_tracker(tmp_path: Path, keys: Keys) -> tuple[Path, str]:
    """A tracker whose one item was written before signing, now enforcing."""
    root = _signing_tracker(tmp_path, "off", keys)
    item_id = TrackerSet(root).add("work_item", "Old", tier=Tier.WORKSPACE)
    TrackerSet(root).discuss(item_id, "an old message")
    _set_mode(root, "enforce")
    return root, item_id


def _adopt(root: Path) -> int:
    from hypergumbo_tracker.cli import main

    with pytest.raises(SystemExit) as exc:
        main(["--tracker-root", str(root), "signing", "adopt"])
    return int(exc.value.code)


def _forge(root: Path, item_id: str) -> None:
    path = TrackerSet(root).workspace.item_path(item_id)
    path.write_text(path.read_text() + _serialize_op({
        "op": "update", "at": "2026-12-14T10:00:00Z", "by": "human",
        "actor": "jgstern", "clock": 99, "nonce": "f0rg", "set": {"priority": 0},
    }))


class TestAdopt:
    def test_old_ops_read_and_a_later_forgery_does_not(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture, mock_human_uid: None,
    ) -> None:
        root, item_id = _old_tracker(tmp_path, keys)
        with pytest.raises(Exception, match="create op rejected"):
            TrackerSet(root).get(item_id)
        _use_key(monkeypatch, tmp_path, _key(keys, "jgstern"))
        assert _adopt(root) == 0
        out = capsys.readouterr().out
        assert "Signing as person:jgstern a manifest of 2 op(s) in 1 item(s)" in out
        written = sorted((root / "tracker" / "manifests").iterdir())
        assert [p.suffix for p in written] == [".json", ".sig"]
        item = TrackerSet(root).get(item_id)
        assert item.rejected_ops == [] and len(item.discussion) == 1
        _forge(root, item_id)
        item = TrackerSet(root).get(item_id)
        assert item.priority == 2
        assert [r["nonce"] for r in item.rejected_ops] == ["f0rg"]

    def test_htrac_verify_counts_the_manifest(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture, mock_human_uid: None,
    ) -> None:
        from hypergumbo_tracker.cli import main

        root, _ = _old_tracker(tmp_path, keys)
        _use_key(monkeypatch, tmp_path, _key(keys, "jgstern"))
        assert _adopt(root) == 0
        capsys.readouterr()
        with pytest.raises(SystemExit) as exc:
            main(["--tracker-root", str(root), "--json", "verify"])
        assert exc.value.code == 0
        data = json.loads(capsys.readouterr().out)
        assert data["manifested"] == 2 and data["failed"] == []

    def test_an_agent_cannot_adopt(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture, mock_agent_uid: None,
    ) -> None:
        root = _signing_tracker(tmp_path, "warn", keys)
        _use_key(monkeypatch, tmp_path, _key(keys, "test_agent"))
        assert _adopt(root) == 1
        assert "signing adopt requires a person" in capsys.readouterr().err
        assert not (root / "tracker" / "manifests").exists()

    def test_no_key(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture, mock_human_uid: None,
    ) -> None:
        root = _signing_tracker(tmp_path, "warn", keys)
        _use_key(monkeypatch, tmp_path, None)
        assert _adopt(root) == 1
        assert "this account has no signing key" in capsys.readouterr().err


def test_adopt_leaves_out_signed_ops_and_reads_a_digests_file(
    keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture, mock_human_uid: None,
) -> None:
    """Plain adopt lists only ops with no accepted signature, so a forged
    signed op is not swept in; --digests lists exactly the file's ops."""
    root, item_id = _old_tracker(tmp_path, keys)
    path = TrackerSet(root).workspace.item_path(item_id)
    forged: dict[str, Any] = {"op": "update", "at": _AT, "by": "human", "actor": "jgstern",
                              "clock": 9, "nonce": "f0rg", "set": {"priority": 0},
                              "sig": "sshsig:AAAA"}
    path.write_text(path.read_text() + _serialize_op(forged))
    _use_key(monkeypatch, tmp_path, _key(keys, "jgstern"))
    assert _adopt(root) == 0
    assert "a manifest of 2 op(s) in 1 item(s)" in capsys.readouterr().out
    assert TrackerSet(root).get(item_id).priority == 2

    from hypergumbo_tracker.cli import main

    listed = tmp_path / "listed.digests"
    listed.write_text(signing.payload_digest(item_id, forged) + "\n" + "f" * 64 + "\n")
    with pytest.raises(SystemExit) as exc:
        main(["--tracker-root", str(root), "signing", "adopt", "--digests", str(listed)])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "a manifest of 1 op(s) in 1 item(s)" in out and "(1 of the file's are not here)" in out
    assert TrackerSet(root).get(item_id).priority == 0
    assert len(list((root / "tracker" / "manifests").glob("*.json"))) == 2
    with pytest.raises(SystemExit) as exc:
        main(["--tracker-root", str(root), "signing", "adopt", "--digests",
              str(tmp_path / "missing")])
    assert exc.value.code == 1
    assert "cannot read" in capsys.readouterr().err


class TestManifestsThatDoNotCount:
    def _tracker_dir(self, tmp_path: Path) -> Path:
        d = tmp_path / "tracker"
        d.mkdir()
        return d

    def test_none(self, keys: Keys, tmp_path: Path) -> None:
        assert signing.load_manifests(self._tracker_dir(tmp_path), keys.trust) == (
            frozenset(), ())

    def test_signed_by_an_agent_key(self, keys: Keys, tmp_path: Path) -> None:
        """The payload says by: human, but the key root certified is an
        agent's: person:test_agent is not its principal."""
        d = self._tracker_dir(tmp_path)
        signing.write_manifest(d, "test_agent", _AT, ["a" * 64], _key(keys, "test_agent"))
        digests, problems = signing.load_manifests(d, keys.trust)
        assert digests == frozenset()
        assert problems[0].endswith("does not verify for person:test_agent")

    def test_edited_after_signing(self, keys: Keys, tmp_path: Path) -> None:
        d = self._tracker_dir(tmp_path)
        path = signing.write_manifest(d, "jgstern", _AT, ["a" * 64], _key(keys, "jgstern"))
        path.write_bytes(signing.manifest_payload("jgstern", _AT, ["a" * 64, "b" * 64]))
        digests, problems = signing.load_manifests(d, keys.trust)
        assert digests == frozenset() and "does not verify" in problems[0]

    def test_no_signature_file(self, keys: Keys, tmp_path: Path) -> None:
        d = self._tracker_dir(tmp_path)
        path = signing.write_manifest(d, "jgstern", _AT, ["a" * 64], _key(keys, "jgstern"))
        path.with_name(path.name + ".sig").unlink()
        assert signing.load_manifests(d, keys.trust)[0] == frozenset()

    @pytest.mark.parametrize(("content", "problem"), [
        (b"{not json", "unreadable"),
        (b'{"v": "other/1", "by": "human"}', "not a manifest of this version by a person"),
        (b'{"v": "hypergumbo-tracker-manifest/1", "by": "agent"}',
         "not a manifest of this version by a person"),
        (b'{"v": "hypergumbo-tracker-manifest/1", "by": "human"}', "unreadable"),
    ])
    def test_malformed(self, keys: Keys, tmp_path: Path, content: bytes,
                       problem: str) -> None:
        d = self._tracker_dir(tmp_path) / signing.MANIFESTS
        d.mkdir()
        (d / "m.json").write_bytes(content)
        (d / "m.json.sig").write_text("x")
        digests, problems = signing.load_manifests(d.parent, keys.trust)
        assert digests == frozenset() and problem in problems[0]

    def test_a_manifest_keeps_any_op_it_lists(self, keys: Keys) -> None:
        """A listed op is applied whatever its signature: how a revoked
        certificate's ops are re-attested (decision 6)."""
        op: dict[str, Any] = {"op": "update", "at": _AT, "by": "human",
                              "actor": "test_agent", "clock": 2, "nonce": "n"}
        op["sig"] = signing.sign_op("WI-a", op, _key(keys, "test_agent"))
        digest = signing.payload_digest("WI-a", op)
        gate = OpGate("enforce", ("sshsig",), keys.trust, "", VerifiedCache(None),
                      frozenset({digest}))
        assert gate.check("WI-a", op) is None
        assert gate.check("WI-a", {**op, "nonce": "m"}) == (
            "signature does not verify for person:test_agent")
        assert gate.check("WI-a", {**op, "nonce": "m", "sig": "other:x"}) == (
            "no signature of an accepted scheme")

    def test_the_manifests_are_in_the_fingerprint(self, keys: Keys) -> None:
        def gate(digests: frozenset[str]) -> OpGate:
            return OpGate("enforce", ("sshsig",), TrustRoot(keys.trust.allowed_signers),
                          "", VerifiedCache(None), digests)
        assert gate(frozenset()).fingerprint != gate(frozenset({"a" * 64})).fingerprint


def test_htrac_verify_warns_of_a_manifest_it_did_not_use(
    keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture, mock_human_uid: None,
) -> None:
    from hypergumbo_tracker.cli import main

    root, _ = _old_tracker(tmp_path, keys)
    signing.write_manifest(root / "tracker", "test_agent", _AT, [], _key(keys, "test_agent"))
    with pytest.raises(SystemExit) as exc:
        main(["--tracker-root", str(root), "verify"])
    assert exc.value.code == 1
    assert "warning: manifest not used:" in capsys.readouterr().err
