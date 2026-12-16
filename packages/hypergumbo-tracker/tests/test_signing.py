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


# ---------------------------------------------------------------------------
# The account's key, from the user's own settings
# ---------------------------------------------------------------------------


class TestUserSigningKey:
    def test_path(self, tmp_path: Path) -> None:
        assert signing.user_settings_path({"XDG_CONFIG_HOME": str(tmp_path)}) == (
            tmp_path / "hypergumbo-tracker" / "config.yaml"
        )
        assert signing.user_settings_path({"HOME": str(tmp_path)}) == (
            tmp_path / ".config" / "hypergumbo-tracker" / "config.yaml"
        )

    def _settings(self, tmp_path: Path, text: str) -> dict[str, str]:
        path = tmp_path / "hypergumbo-tracker" / "config.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return {"XDG_CONFIG_HOME": str(tmp_path)}

    def test_absent(self, tmp_path: Path) -> None:
        assert signing.user_signing_key({"XDG_CONFIG_HOME": str(tmp_path)}) is None
        assert signing.user_signing_key(self._settings(tmp_path, "other: 1\n")) is None

    def test_set(self, tmp_path: Path, keys: Keys) -> None:
        env = self._settings(tmp_path, f"signing:\n  key: {keys.alice.certificate}\n")
        assert signing.user_signing_key(env) == keys.alice

    @pytest.mark.parametrize(("text", "match"), [
        ("signing: [\n", "not valid YAML"),
        ("signing: /a/path\n", "must name a certificate"),
        ("signing:\n  key: 3\n", "must name a certificate"),
        ("signing:\n  key: /no/such-cert.pub\n", "does not exist"),
    ])
    def test_unusable(self, tmp_path: Path, text: str, match: str) -> None:
        with pytest.raises(SigningError, match=match):
            signing.user_signing_key(self._settings(tmp_path, text))


# ---------------------------------------------------------------------------
# Ops are signed as they are written
# ---------------------------------------------------------------------------


def _signing_tracker(tmp_path: Path, mode: str, keys: Keys | None = None) -> Path:
    """A tracker under *tmp_path* with ``signing.mode`` *mode*, and the
    anchors of *keys* in ``.agent/tracker/allowed_signers`` when given."""
    import yaml
    from helpers import make_test_config_dict

    root = tmp_path / ".agent"
    for d in ("tracker/.ops", "tracker-workspace/.ops", "tracker-workspace/stealth"):
        (root / d).mkdir(parents=True)
    text = yaml.safe_dump(make_test_config_dict(signing={"mode": mode}))
    (root / "tracker" / "config.yaml").write_text(text)
    (root / "tracker-workspace" / "config.yaml").write_text(text)
    if keys is not None:
        (root / "tracker" / "allowed_signers").write_text(
            keys.trust.allowed_signers.read_text(),
        )
    return root


def _use_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: SigningKey | None) -> None:
    conf = tmp_path / "xdg"
    (conf / "hypergumbo-tracker").mkdir(parents=True)
    if key is not None:
        (conf / "hypergumbo-tracker" / "config.yaml").write_text(
            f"signing:\n  key: {key.certificate}\n",
        )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(conf))


def _all_verify(root: Path, trust: TrustRoot) -> list[tuple[str, str]]:
    from hypergumbo_tracker.store import _parse_ops_file

    results = []
    for path in sorted(root.rglob(".*.ops")):
        item_id = path.name[1:-4]
        for op in _parse_ops_file(path):
            results.append((op["op"], verify_op(item_id, op, trust).reason))
    return results


class TestSignedAtWrite:
    def test_every_writer_signs(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None,
    ) -> None:
        """add, update, discuss and a reconcile op all verify for the agent."""
        import shutil

        from hypergumbo_tracker.models import Tier
        from hypergumbo_tracker.trackerset import TrackerSet

        _use_key(monkeypatch, tmp_path, keys.certify("test_agent", "agent:test_agent"))
        root = _signing_tracker(tmp_path, "warn", keys)
        ts = TrackerSet(root)
        item_id = ts.add("work_item", "Signed", tier=Tier.WORKSPACE)
        ts.update(item_id, set_fields={"priority": 1})
        ts.discuss(item_id, "a message with: a colon and \"quotes\"")
        shutil.copy(ts.workspace.item_path(item_id), ts.canonical.item_path(item_id))
        assert item_id in ts.reconcile()
        results = _all_verify(root, keys.trust)
        ops = [op for op, _ in results]
        assert {"create", "update", "discuss", "reconcile"} <= set(ops)
        assert all(reason == "signed by agent:test_agent" for _, reason in results), results
        item = ts.get(item_id)
        assert item.priority == 1  # compile reads past the sig field
        assert item.rejected_ops == []

    def test_off_signs_nothing(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None,
    ) -> None:
        from hypergumbo_tracker.models import Tier
        from hypergumbo_tracker.trackerset import TrackerSet

        _use_key(monkeypatch, tmp_path, keys.certify("test_agent", "agent:test_agent"))
        root = _signing_tracker(tmp_path, "off")
        TrackerSet(root).add("work_item", "Unsigned", tier=Tier.WORKSPACE)
        assert _all_verify(root, keys.trust) == [("create", "unsigned")]

    def test_warn_without_a_key_writes_unsigned_and_says_so_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture, mock_agent_uid: None,
    ) -> None:
        from hypergumbo_tracker.models import Tier
        from hypergumbo_tracker.trackerset import TrackerSet

        _use_key(monkeypatch, tmp_path, None)
        root = _signing_tracker(tmp_path, "warn")
        ts = TrackerSet(root)
        item_id = ts.add("work_item", "No key", tier=Tier.WORKSPACE)
        ts.discuss(item_id, "second write")
        err = capsys.readouterr().err
        assert err.count("warning: ops are written unsigned") == 1
        assert "this account has no signing key: set signing.key in" in err
        assert len(ts.get(item_id).discussion) == 1

    def test_enforce_without_a_key_refuses_the_write(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_agent_uid: None,
    ) -> None:
        from hypergumbo_tracker.models import Tier
        from hypergumbo_tracker.trackerset import TrackerSet

        _use_key(monkeypatch, tmp_path, None)
        root = _signing_tracker(tmp_path, "enforce")
        with pytest.raises(SigningError, match=r"not written \(signing\.mode is enforce\)"):
            TrackerSet(root).add("work_item", "Refused", tier=Tier.WORKSPACE)
        assert list(root.rglob(".*.ops")) == []

    def test_enforce_refuses_an_append_and_leaves_the_file(
        self, keys: Keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None,
    ) -> None:
        """A key ssh-keygen cannot use (its private half gone) fails inside
        the append's lock; the file is as it was."""
        import shutil

        from hypergumbo_tracker.models import Tier
        from hypergumbo_tracker.trackerset import TrackerSet

        d = tmp_path / "k"
        d.mkdir()
        key = keys.certify("test_agent", "agent:test_agent")
        cert = d / "test_agent-cert.pub"
        shutil.copy(key.certificate, cert)
        shutil.copy(key.certificate.with_name("test_agent"), d / "test_agent")
        _use_key(monkeypatch, tmp_path, SigningKey(cert))
        root = _signing_tracker(tmp_path, "enforce", keys)
        ts = TrackerSet(root)
        item_id = ts.add("work_item", "Then broken", tier=Tier.WORKSPACE)
        path = ts.workspace.item_path(item_id)
        before = path.read_text()
        (d / "test_agent").unlink()
        with pytest.raises(SigningError, match="not written"):
            ts.discuss(item_id, "refused")
        assert path.read_text() == before

    def test_the_cli_reports_a_refusal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture, mock_agent_uid: None,
    ) -> None:
        from hypergumbo_tracker.cli import main

        _use_key(monkeypatch, tmp_path, None)
        root = _signing_tracker(tmp_path, "enforce")
        with pytest.raises(SystemExit) as exc:
            main(["--tracker-root", str(root), "add", "--kind", "work_item",
                  "--title", "Refused"])
        assert exc.value.code == 1
        assert "error: not written (signing.mode is enforce)" in capsys.readouterr().err


def test_every_production_compile_names_its_gate() -> None:
    """No production call of compile_ops leaves the gate out (ADR-0066
    decision 8: an op that fails is not applied, on every path that reads
    items, the write-side authority checks included)."""
    import ast

    src = Path(signing.__file__).parent
    missing = []
    for path in sorted(src.glob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "id", getattr(node.func, "attr", None)) == "compile_ops"
                and not any(k.arg == "gate" for k in node.keywords)
            ):
                missing.append(f"{path.name}:{node.lineno}")
    assert missing == []
