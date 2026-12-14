# SPDX-License-Identifier: MPL-2.0
"""Signing and verifying ops (ADR-0066 decisions 1-3, 6, 13), with the real
``ssh-keygen``: a throwaway anchor certifies a person's key (``person:alice``)
and an agent's (``agent:alice_agent``), and every case the ADR lists as
stopped is checked against a signature made for real.
"""
from __future__ import annotations

import datetime
import subprocess
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_tracker import signing
from hypergumbo_tracker.signing import (
    SigningError,
    SigningKey,
    TrustRoot,
    canonical_payload,
    format_sig,
    parse_sig,
    payload_digest,
    principal,
    sign_op,
    verify_op,
    verify_time,
)


def _keygen(*args: str) -> None:
    subprocess.run(["ssh-keygen", "-q", *args], check=True,  # noqa: S607
                   capture_output=True)


class Keys:
    """An anchor, two certified accounts and a trust root, under *d*."""

    def __init__(self, d: Path) -> None:
        self.d = d
        _keygen("-t", "ed25519", "-N", "", "-C", "anchor", "-f", str(d / "anchor"))
        self.alice = self.certify("alice", "person:alice")
        self.agent = self.certify("alice_agent", "agent:alice_agent")
        line = (
            f'* namespaces="{signing.NAMESPACE_OP}",cert-authority '
            + (d / "anchor.pub").read_text().strip()
        )
        (d / "allowed_signers").write_text(line + "\n")
        self.trust = TrustRoot(allowed_signers=d / "allowed_signers")

    def certify(self, name: str, principal: str,
                validity: str = "20200101:20990101") -> SigningKey:
        key = self.d / name
        if not key.exists():
            _keygen("-t", "ed25519", "-N", "", "-C", name, "-f", str(key))
        _keygen("-s", str(self.d / "anchor"), "-I", name, "-n", principal,
                "-V", validity, f"{key}.pub")
        return SigningKey(certificate=Path(f"{key}-cert.pub"))


@pytest.fixture(scope="module")
def keys(tmp_path_factory: pytest.TempPathFactory) -> Keys:
    return Keys(tmp_path_factory.mktemp("keys"))


def _op(**over: Any) -> dict[str, Any]:
    op: dict[str, Any] = {
        "op": "update", "at": "2026-12-14T00:00:00Z", "by": "human",
        "actor": "alice", "clock": 5, "nonce": "ab12",
        "set": {"status": "done"},
    }
    op.update(over)
    return op


def _signed(keys: Keys, key: SigningKey, item: str = "WI-a", **over: Any) -> dict:
    op = _op(**over)
    op["sig"] = sign_op(item, op, key)
    return op


class TestPayload:
    def test_sig_is_not_signed_and_key_order_does_not_matter(self) -> None:
        a = _op()
        b = dict(reversed(list(_op(sig="sshsig:xyz").items())))
        assert canonical_payload("WI-a", a) == canonical_payload("WI-a", b)

    def test_item_and_every_field_are_covered(self) -> None:
        base = canonical_payload("WI-a", _op())
        assert canonical_payload("WI-b", _op()) != base
        for field, value in [("clock", 6), ("at", "2026-12-15T00:00:00Z"),
                             ("by", "agent"), ("nonce", "zz"), ("for", "bob")]:
            assert canonical_payload("WI-a", _op(**{field: value})) != base

    def test_shape(self) -> None:
        assert canonical_payload("WI-a", {"op": "x", "n": "é"}) == (
            '{"item":"WI-a","op":{"n":"é","op":"x"},"v":"hypergumbo-tracker-op/1"}'
        ).encode()

    def test_dates_from_yaml_are_written_iso(self) -> None:
        at = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
        assert b'"at":"2026-01-02T03:04:05+00:00"' in canonical_payload("I", {"at": at})
        assert b'"d":"2026-01-02"' in canonical_payload("I", {"d": at.date()})

    def test_unrepresentable_values_are_refused(self) -> None:
        with pytest.raises(TypeError):
            canonical_payload("I", {"x": object()})

    def test_digest(self) -> None:
        assert len(payload_digest("WI-a", _op())) == 64
        assert payload_digest("WI-a", _op()) == payload_digest("WI-a", _op(sig="sshsig:q"))


class TestFields:
    def test_principal(self) -> None:
        assert principal("human", "alice") == "person:alice"
        assert principal("agent", "a_agent") == "agent:a_agent"
        assert principal(None, "x") == "agent:x"

    def test_parse_and_format(self) -> None:
        value = "sshsig:AAA mldsa:BBB junk :x y:"
        assert parse_sig(value) == [("sshsig", "AAA"), ("mldsa", "BBB")]
        assert format_sig(parse_sig(value)) == "sshsig:AAA mldsa:BBB"
        assert parse_sig(None) == []
        assert parse_sig(["sshsig:AAA"]) == []

    @pytest.mark.parametrize(("at", "expected"), [
        ("2026-12-14T01:02:03Z", "20261214010203Z"),
        ("2026-12-14T01:02:03+01:00", "20261214000203Z"),
        ("2026-12-14T01:02:03", "20261214010203Z"),
        (datetime.datetime(2026, 12, 14, 1, 2, 3), "20261214010203Z"),
        ("not a time", None),
        (None, None),
    ])
    def test_verify_time(self, at: object, expected: str | None) -> None:
        assert verify_time(at) == expected


class TestSignAndVerify:
    def test_a_person_op_signed_by_the_person_verifies(self, keys: Keys) -> None:
        op = _signed(keys, keys.alice)
        assert op["sig"].startswith("sshsig:") and " " not in op["sig"]
        verdict = verify_op("WI-a", op, keys.trust)
        assert verdict.ok and verdict.reason == "signed by person:alice"

    def test_an_agent_op_signed_by_the_agent_verifies(self, keys: Keys) -> None:
        op = _signed(keys, keys.agent, by="agent", actor="alice_agent")
        assert verify_op("WI-a", op, keys.trust).ok

    def test_threat_1_an_agent_claiming_to_be_a_person(self, keys: Keys) -> None:
        """The agent's own certificate says agent:, so by: human fails."""
        op = _signed(keys, keys.agent, actor="alice_agent")  # by: human
        verdict = verify_op("WI-a", op, keys.trust)
        assert not verdict.ok
        assert verdict.reason == "signature does not verify for person:alice_agent"

    def test_threat_2_and_3_one_account_writing_as_another(self, keys: Keys) -> None:
        op = _signed(keys, keys.agent, by="agent", actor="other_agent")
        assert not verify_op("WI-a", op, keys.trust).ok
        op = _signed(keys, keys.alice, actor="bob")
        assert not verify_op("WI-a", op, keys.trust).ok

    def test_threat_4_replay_to_another_item_or_time(self, keys: Keys) -> None:
        op = _signed(keys, keys.alice)
        assert not verify_op("WI-b", op, keys.trust).ok
        moved = dict(op, clock=99)
        assert not verify_op("WI-a", moved, keys.trust).ok
        redated = dict(op, at="2026-12-30T00:00:00Z")
        assert not verify_op("WI-a", redated, keys.trust).ok

    def test_a_key_the_anchor_did_not_certify(self, keys: Keys, tmp_path: Path) -> None:
        _keygen("-t", "ed25519", "-N", "", "-f", str(tmp_path / "stray"))
        _keygen("-s", str(tmp_path / "stray"), "-I", "s", "-n", "person:alice",
                str(tmp_path / "stray.pub"))  # self-certified
        op = _signed(keys, SigningKey(tmp_path / "stray-cert.pub"))
        assert not verify_op("WI-a", op, keys.trust).ok

    def test_a_certificate_is_judged_at_the_ops_time(self, keys: Keys) -> None:
        old = keys.certify("carol", "person:carol", validity="20200101:20210101")
        in_time = _signed(keys, old, actor="carol", at="2020-06-01T00:00:00Z")
        assert verify_op("WI-a", in_time, keys.trust).ok
        late = _signed(keys, old, actor="carol", at="2026-06-01T00:00:00Z")
        assert not verify_op("WI-a", late, keys.trust).ok

    def test_a_revoked_certificate(self, keys: Keys, tmp_path: Path) -> None:
        dave = keys.certify("dave", "person:dave")
        op = _signed(keys, dave, actor="dave")
        krl = tmp_path / "revoked.krl"
        _keygen("-k", "-f", str(krl), str(dave.certificate))
        revoking = TrustRoot(keys.trust.allowed_signers, krl=krl)
        assert not verify_op("WI-a", op, revoking).ok
        assert verify_op("WI-a", _signed(keys, keys.alice), revoking).ok

    def test_unsigned(self, keys: Keys) -> None:
        assert verify_op("WI-a", _op(), keys.trust).reason == "unsigned"

    def test_only_accepted_schemes_count(self, keys: Keys) -> None:
        op = _signed(keys, keys.alice)
        assert verify_op("WI-a", op, keys.trust, accepted=()).reason == (
            "no signature of an accepted scheme"
        )
        op["sig"] = "mldsa:QUFB " + op["sig"]  # a scheme this release lacks
        assert verify_op("WI-a", op, keys.trust, accepted=("sshsig", "mldsa")).ok

    def test_a_garbled_signature(self, keys: Keys) -> None:
        op = _signed(keys, keys.alice)
        op["sig"] = "sshsig:AAAA" + op["sig"][len("sshsig:") + 4:]
        assert not verify_op("WI-a", op, keys.trust).ok


class TestFailures:
    def test_no_ssh_keygen(self, monkeypatch: pytest.MonkeyPatch, keys: Keys) -> None:
        monkeypatch.setattr(signing.shutil, "which", lambda _n: None)
        with pytest.raises(SigningError, match="ssh-keygen not found"):
            sign_op("WI-a", _op(), keys.alice)

    def test_a_key_that_cannot_sign(self, tmp_path: Path) -> None:
        with pytest.raises(SigningError, match="could not sign"):
            sign_op("WI-a", _op(), SigningKey(tmp_path / "missing-cert.pub"))


# ---------------------------------------------------------------------------
# Where the anchors come from, and the revocation list's own signature
# ---------------------------------------------------------------------------


def _sign_krl(keys: Keys, directory: Path, *certs: SigningKey) -> None:
    krl = directory / signing.KRL
    _keygen("-k", "-f", str(krl), *[str(c.certificate) for c in certs])
    _keygen("-Y", "sign", "-n", signing.NAMESPACE_KRL, "-f", str(keys.d / "anchor"),
            str(krl))


def _git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / ".agent" / "tracker").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    return repo


@pytest.fixture()
def unprotected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hypergumbo_tracker import protected_config

    monkeypatch.setattr(protected_config, "PROTECTED_ROOT", tmp_path / "absent")


class TestTrustRoot:
    def test_anchor_keys(self, keys: Keys) -> None:
        anchors = signing.anchor_keys(keys.trust.allowed_signers)
        assert len(anchors) == 1 and anchors[0].startswith("ssh-ed25519 ")

    def test_in_repo(self, keys: Keys, tmp_path: Path, unprotected: None) -> None:
        tracker = _git_repo(tmp_path) / ".agent" / "tracker"
        assert signing.find_trust_root(tracker) is None
        (tracker / "allowed_signers").write_text(keys.trust.allowed_signers.read_text())
        source = signing.find_trust_root(tracker)
        assert source is not None and source.where == "in-repo"
        assert source.root.krl is None

    def test_a_protected_host_reads_only_root_s_copy(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from helpers import make_test_config_dict
        import yaml

        from hypergumbo_tracker import protected_config

        root = tmp_path / "etc"
        root.mkdir()
        monkeypatch.setattr(protected_config, "PROTECTED_ROOT", root)
        repo = _git_repo(tmp_path)
        tracker = repo / ".agent" / "tracker"
        (tracker / "allowed_signers").write_text("decoy\n")
        target = root / protected_config.legible_repo_id(repo)
        target.mkdir()
        (target / "config.yaml").write_text(yaml.safe_dump(make_test_config_dict()))
        assert signing.find_trust_root(tracker) is None  # the decoy is not read
        (target / "allowed_signers").write_text(keys.trust.allowed_signers.read_text())
        source = signing.find_trust_root(tracker)
        assert source is not None and source.where == "host-protected"
        assert source.root.allowed_signers == target / "allowed_signers"

    def test_a_signed_krl_is_used(self, keys: Keys, tmp_path: Path, unprotected: None) -> None:
        tracker = _git_repo(tmp_path) / ".agent" / "tracker"
        (tracker / "allowed_signers").write_text(keys.trust.allowed_signers.read_text())
        erin = keys.certify("erin", "person:erin")
        _sign_krl(keys, tracker, erin)
        source = signing.find_trust_root(tracker)
        assert source is not None and source.root.krl == tracker / signing.KRL
        op = _signed(keys, erin, actor="erin")
        assert not verify_op("WI-a", op, source.root).ok

    def test_an_unsigned_krl_is_refused(self, keys: Keys, tmp_path: Path, unprotected: None) -> None:
        tracker = _git_repo(tmp_path) / ".agent" / "tracker"
        (tracker / "allowed_signers").write_text(keys.trust.allowed_signers.read_text())
        _keygen("-k", "-f", str(tracker / signing.KRL), str(keys.agent.certificate))
        with pytest.raises(signing.TrustError, match="has no signature"):
            signing.find_trust_root(tracker)

    def test_a_tampered_krl_is_refused(self, keys: Keys, tmp_path: Path, unprotected: None) -> None:
        tracker = _git_repo(tmp_path) / ".agent" / "tracker"
        (tracker / "allowed_signers").write_text(keys.trust.allowed_signers.read_text())
        _sign_krl(keys, tracker, keys.agent)
        # An older or edited list under the same signature.
        _keygen("-k", "-f", str(tracker / signing.KRL), str(keys.alice.certificate))
        with pytest.raises(signing.TrustError, match="does not verify"):
            signing.find_trust_root(tracker)


# ---------------------------------------------------------------------------
# htrac verify
# ---------------------------------------------------------------------------


def _write_signed_ops(path: Path, item_id: str, ops: list[dict], key: SigningKey | None) -> None:
    """Serialize ops as the store does; sign each op as it reads back."""
    from hypergumbo_tracker.store import _parse_ops_file, _serialize_op

    out = []
    for op in ops:
        path.write_text(_serialize_op(op))
        back = _parse_ops_file(path)[0]
        if key is not None:
            back["sig"] = sign_op(item_id, back, key)
        out.append(_serialize_op(back))
    path.write_text("".join(out))


def _create(actor: str, by: str) -> dict[str, Any]:
    return {"op": "create", "at": "2026-12-14T00:00:00Z", "by": by, "actor": actor,
            "clock": 1, "nonce": "c1",
            "data": {"kind": "work_item", "title": "T", "status": "todo_hard",
                     "priority": 2}}


class TestVerifyCommand:
    def _repo(self, keys: Keys, tmp_path: Path) -> Path:
        repo = _git_repo(tmp_path)
        agent = repo / ".agent"
        (agent / "tracker" / ".ops").mkdir()
        (agent / "tracker-workspace" / ".ops").mkdir(parents=True)
        (agent / "tracker-workspace" / "stealth").mkdir()
        (agent / "tracker" / "allowed_signers").write_text(
            keys.trust.allowed_signers.read_text(),
        )
        return agent

    def _run(self, agent: Path, *extra: str) -> int:
        from hypergumbo_tracker.cli import main

        with pytest.raises(SystemExit) as exc:
            main(["--tracker-root", str(agent), *extra, "verify"])
        return int(exc.value.code)

    def test_all_signed(
        self, keys: Keys, tmp_path: Path, unprotected: None,
        capsys: pytest.CaptureFixture,
    ) -> None:
        agent = self._repo(keys, tmp_path)
        _write_signed_ops(agent / "tracker" / ".ops" / ".WI-a.ops", "WI-a",
                          [_create("alice", "human")], keys.alice)
        assert self._run(agent) == 0
        assert "1 op(s) checked against the in-repo anchors: 0 failed" in (
            capsys.readouterr().out
        )

    def test_a_forged_op_is_reported(
        self, keys: Keys, tmp_path: Path, unprotected: None,
        capsys: pytest.CaptureFixture,
    ) -> None:
        """Threat 1 end to end: the agent signs an op claiming by: human."""
        agent = self._repo(keys, tmp_path)
        _write_signed_ops(agent / "tracker" / ".ops" / ".WI-a.ops", "WI-a",
                          [_create("alice_agent", "human")], keys.agent)
        (agent / "tracker" / ".ops" / ".WI-b.ops").write_text("- [unclosed\n")
        assert self._run(agent) == 1
        out = capsys.readouterr().out
        assert ("WI-a op 0 (create, 2026-12-14T00:00:00Z): signature does not "
                "verify for person:alice_agent") in out
        assert "WI-b file:" in out

    def test_json(
        self, keys: Keys, tmp_path: Path, unprotected: None,
        capsys: pytest.CaptureFixture,
    ) -> None:
        import json

        agent = self._repo(keys, tmp_path)
        _write_signed_ops(agent / "tracker" / ".ops" / ".WI-a.ops", "WI-a",
                          [_create("alice", "human")], None)
        assert self._run(agent, "--json") == 1
        out = json.loads(capsys.readouterr().out)
        assert out["anchors"] == "in-repo" and out["ops"] == 1
        assert out["failed"][0]["reason"] == "unsigned"

    def test_no_anchors(
        self, keys: Keys, tmp_path: Path, unprotected: None,
        capsys: pytest.CaptureFixture,
    ) -> None:
        agent = self._repo(keys, tmp_path)
        (agent / "tracker" / "allowed_signers").unlink()
        assert self._run(agent) == 1
        assert "no anchors to verify against" in capsys.readouterr().err

    def test_a_refused_krl(
        self, keys: Keys, tmp_path: Path, unprotected: None,
        capsys: pytest.CaptureFixture,
    ) -> None:
        agent = self._repo(keys, tmp_path)
        _keygen("-k", "-f", str(agent / "tracker" / signing.KRL),
                str(keys.agent.certificate))
        assert self._run(agent) == 1
        assert "has no signature" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# signing.mode and signing.accepted
# ---------------------------------------------------------------------------


class TestSigningConfig:
    def _parse(self, signing_section: object) -> Any:
        from helpers import make_test_config_dict

        from hypergumbo_tracker.models import _parse_config_dict

        raw = make_test_config_dict()
        if signing_section is not None:
            raw["signing"] = signing_section
        return _parse_config_dict(raw)

    def test_absent_is_off(self) -> None:
        config = self._parse(None)
        assert config.signing_mode == "off" and config.signing_accepted == ["sshsig"]

    def test_set(self) -> None:
        config = self._parse({"mode": "enforce", "accepted": ["sshsig", "other"]})
        assert config.signing_mode == "enforce"
        assert config.signing_accepted == ["sshsig", "other"]

    def test_an_unknown_mode_is_refused(self) -> None:
        from hypergumbo_tracker.models import ConfigValidationError

        with pytest.raises(ConfigValidationError, match=r"'signing\.mode' must be one of"):
            self._parse({"mode": "strict"})

    @pytest.mark.parametrize("accepted", ["sshsig", [""], [1]])
    def test_accepted_must_be_a_list_of_names(self, accepted: object) -> None:
        from hypergumbo_tracker.models import ConfigValidationError

        with pytest.raises(ConfigValidationError, match=r"'signing\.accepted' must be"):
            self._parse({"accepted": accepted})
