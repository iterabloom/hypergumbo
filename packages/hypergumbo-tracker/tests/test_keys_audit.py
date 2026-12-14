# SPDX-License-Identifier: MPL-2.0
"""``htrac keys audit`` (ADR-0066 decision 11): each failure it can report,
produced by a test that sets up that fault on a host made by
``test_keys.Host`` (real ``ssh-keygen``, keys and certificates under
``tmp_path``). What the audit reads of the system (passwd, groups, sudoers,
``sshd``, agent sockets) comes through a ``Probe`` the test fills in;
``sudo`` and ``sshd`` are never run for real here.
"""

from __future__ import annotations

import datetime
import json
import os
import shutil
import socket
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_keys import ACCOUNTS, NOW, Host, _cli

from hypergumbo_tracker import keys as k

ME = os.getuid()


def _entry(name: str, uid: int) -> Any:
    return type("P", (), {"pw_name": name, "pw_uid": uid, "pw_gid": uid})()


class Clean:
    """A host set up by the wizard, the anchors committed, and a probe of a
    host with nothing wrong: what each test then breaks one thing of."""

    def __init__(self, host: Host) -> None:
        self.h = host
        for account in ACCOUNTS:
            host.init(account)
        k.run(host.setup())
        self.commit(k.ALLOWED_SIGNERS)
        self.accounts = dict(ACCOUNTS)
        self.passwd = [_entry("jgstern", 70001), _entry("test_agent", 70002)]
        self.probe = k.Probe(
            passwd=lambda: self.passwd,
            group=lambda name: set(),
            sudo=lambda account: False,
            forwarding=lambda account: False,
            sockets=lambda uid: [],
            root_uid=ME,
        )
        self.probe.uid_of = lambda account: ME  # type: ignore[method-assign]

    def commit(self, name: str) -> None:
        shutil.copy(self.h.dir / name, self.h.repo / ".agent" / "tracker" / name)

    def audit(self, *, mode: str = "enforce",
              now: datetime.datetime = NOW) -> list[k.Finding]:
        return k.audit(self.h.repo, self.h.dir, self.accounts, signing_mode=mode,
                       now=now, probe=self.probe)

    def failures(self, **kw: Any) -> list[str]:
        return [f.text for f in self.audit(**kw) if f.status == "fail"]


@pytest.fixture()
def clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Clean:
    return Clean(Host(tmp_path, monkeypatch))


def _short_dir() -> Path:
    """A directory with a path short enough for a unix socket."""
    return Path(tempfile.mkdtemp(prefix="ssh-", dir="/tmp"))


def test_a_clean_host_has_no_failure(clean: Clean) -> None:
    findings = clean.audit()
    assert [f.text for f in findings if f.status == "fail"] == []
    statuses = {f.text: f.status for f in findings}
    assert statuses["jgstern is certified as person:jgstern"] == "ok"
    assert statuses["agent test_agent has no sudo"] == "ok"
    assert statuses["signing.mode is enforce"] == "ok"
    assert any(f.status == "unchecked" and "forge settings" in f.text for f in findings)


def _hours(c: Clean, account: str) -> datetime.datetime:
    expiry = k.certificate_expiry(c.h.dir / "certs" / f"{account}-cert.pub")
    assert expiry is not None
    return expiry


#: Each fault: what breaks it (returning the audit's keyword arguments when
#: the fault is in them), and a piece of the failure it must produce.
FAULTS: dict[str, tuple[Callable[[Clean], Any], str]] = {
    "a writer has no certificate": (
        lambda c: (c.h.dir / "certs" / "test_agent-cert.pub").unlink(),
        "test_agent can write the repository and has no certificate"),
    "a certificate names a non-writer": (
        lambda c: c.accounts.pop("test_agent") and None,
        "a certificate names test_agent, who cannot write the repository"),
    "the role differs from the config's": (
        lambda c: c.accounts.update(jgstern="agent"),
        "jgstern is certified as person:jgstern; the config proposes agent:jgstern"),
    "a certificate that cannot be read": (
        lambda c: (c.h.dir / "certs" / "jgstern-cert.pub").write_text("not a certificate"),
        "jgstern is certified as ; the config proposes person:jgstern"),
    "a revoked certificate": (
        lambda c: k.run(k.plan_revoke(c.h.host(), "test_agent", [])),
        "test_agent's certificate is revoked"),
    "an expired certificate": (
        lambda c: {"now": _hours(c, "jgstern") + datetime.timedelta(days=1)},
        "jgstern's certificate expired on"),
    "an account sharing a uid": (
        lambda c: c.passwd.append(_entry("twin", ME)),
        "test_agent shares uid"),
    "an agent in the sudo group": (
        lambda c: setattr(c.probe, "group", lambda g: {"test_agent"} if g == "sudo" else set()),
        "agent test_agent is in group sudo"),
    "sudoers lets an agent run commands": (
        lambda c: setattr(c.probe, "sudo", lambda a: True),
        "sudoers lets agent test_agent run commands"),
    "agent forwarding into an agent": (
        lambda c: setattr(c.probe, "forwarding", lambda a: True),
        "sshd forwards an ssh-agent into agent test_agent"),
    "a key others can read": (
        lambda c: k.key_path(c.h.homes["jgstern"]).chmod(0o644),
        "jgstern's key: "),
    "a ~/.ssh others can enter": (
        lambda c: k.key_path(c.h.homes["test_agent"]).parent.chmod(0o755),
        "test_agent's ~/.ssh: "),
    "a key owned by another account": (
        lambda c: setattr(c.probe, "uid_of", lambda a: ME + 1 if a == "jgstern" else ME),
        "jgstern's key: "),
    "a key that does not exist": (
        lambda c: k.key_path(c.h.homes["jgstern"]).unlink(),
        "does not exist"),
    "an account this host does not have": (
        lambda c: c.accounts.update(ghost="person"),
        "this host has no account 'ghost'"),
    "an anchor others can reach": (
        lambda c: (c.h.dir / "anchor").chmod(0o755),
        "the anchor's directory: "),
    "an anchor not root's": (
        lambda c: setattr(c.probe, "root_uid", ME + 1),
        "the anchor's directory: "),
    "allowed_signers not committed": (
        lambda c: (c.h.repo / ".agent" / "tracker" / "allowed_signers").unlink(),
        "allowed_signers is missing: cp "),
    "allowed_signers differs": (
        lambda c: (c.h.repo / ".agent" / "tracker" / "allowed_signers").write_text("x\n"),
        "allowed_signers differs from"),
    "the revocation list not committed": (
        lambda c: k.run(k.plan_revoke(c.h.host(), "test_agent", [])),
        "revoked.krl is missing"),
}


@pytest.mark.parametrize("fault", sorted(FAULTS))
def test_each_fault_fails_the_audit(clean: Clean, fault: str) -> None:
    make, expected = FAULTS[fault]
    assert clean.failures() == []
    made = make(clean)
    kw = made if isinstance(made, dict) else {}
    failures = clean.failures(**kw)
    assert any(expected in text for text in failures), failures


def test_an_agent_socket_others_can_reach(clean: Clean) -> None:
    exposed = _short_dir()
    path = exposed / "agent.1"
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(path))
            exposed.chmod(0o755)
            clean.probe.sockets = lambda uid: [path]
            assert any("ssh-agent" in t and "can be reached" in t for t in clean.failures())
            exposed.chmod(0o700)
            path.chmod(0o600)
            assert clean.failures() == []
    finally:
        path.unlink(missing_ok=True)
        exposed.rmdir()


def test_reported_not_failed(clean: Clean) -> None:
    soon = _hours(clean, "jgstern") - datetime.timedelta(days=10)
    reports = [f.text for f in clean.audit(mode="warn", now=soon) if f.status == "report"]
    assert "signing.mode is warn" in reports
    assert any(t.startswith("jgstern's certificate expires on") for t in reports)


def test_unchecked_when_this_account_cannot_see(clean: Clean) -> None:
    clean.probe.sudo = lambda a: None
    clean.probe.forwarding = lambda a: None
    unchecked = [f.text for f in clean.audit() if f.status == "unchecked"]
    assert any("test_agent's sudo rights" in t for t in unchecked)
    assert any("agent forwarding into test_agent" in t for t in unchecked)

    class Unreadable:
        """A key file behind another account's ~/.ssh (root reads through
        a mode, so the test makes the refusal itself)."""

        def stat(self) -> None:
            raise PermissionError

        def __str__(self) -> str:
            return "/home/x/.ssh/key"

    found = k._private(Unreadable(), 1, "x's key")  # type: ignore[arg-type]
    assert found == k.Finding("unchecked", "x's key: /home/x/.ssh/key cannot be read "
                                           "from this account")


def test_no_anchor_on_this_host(clean: Clean) -> None:
    for name in ("anchor", "anchor.pub"):
        (clean.h.dir / "anchor" / name).unlink()
    (clean.h.dir / "anchor").rmdir()
    assert "the anchor's key is not kept on this host" in [f.text for f in clean.audit()]


def test_through_the_cli(
    clean: Clean, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    monkeypatch.setattr(k, "writers", lambda repo: sorted(ACCOUNTS))
    # A fault that fails whichever account runs the audit (CI runs as root).
    (clean.h.repo / ".agent" / "tracker" / "allowed_signers").unlink()
    assert _cli(clean.h, "keys", "audit") == 1
    captured = capsys.readouterr()
    assert "[fail] " in captured.out and "check(s) failed" in captured.err
    assert _cli(clean.h, "--json", "keys", "audit") == 1
    data = json.loads(capsys.readouterr().out)
    assert {"status", "text"} <= set(data[0])
    monkeypatch.setattr(k, "audit", lambda *a, **kw: [k.Finding("ok", "fine")])
    assert _cli(clean.h, "keys", "audit") == 0
    assert "[ok] fine" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# The probe's own readings
# ---------------------------------------------------------------------------


def _ran(monkeypatch: pytest.MonkeyPatch, stdout: str, code: int = 0) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, code, stdout, "")
    monkeypatch.setattr(k.subprocess, "run", fake)
    return calls


def test_sudo_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 60001)
    assert k._sudo_allowed("a") is None  # not root
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    calls = _ran(monkeypatch, "User a is not allowed to run sudo on h.\n")
    assert k._sudo_allowed("a") is False
    assert calls[0][1:] == ["-n", "-l", "-U", "a"]
    _ran(monkeypatch, "User a may run the following commands on h:\n    (ALL) ALL\n")
    assert k._sudo_allowed("a") is True
    _ran(monkeypatch, "", code=1)
    assert k._sudo_allowed("a") is None


def test_forwarding_reading(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(k.shutil, "which", lambda name: str(tmp_path / "no-sshd"))
    assert k._forwarding("a") is False  # no sshd on this host
    sshd = tmp_path / "sshd"
    sshd.write_text("")
    monkeypatch.setattr(k.shutil, "which", lambda name: str(sshd))
    monkeypatch.setattr(os, "geteuid", lambda: 60001)
    assert k._forwarding("a") is None  # not root
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    calls = _ran(monkeypatch, "allowagentforwarding yes\n")
    assert k._forwarding("a") is True
    assert calls[0][1:] == ["-T", "-C", "user=a,host=localhost,addr=127.0.0.1"]
    _ran(monkeypatch, "allowagentforwarding no\n")
    assert k._forwarding("a") is False
    _ran(monkeypatch, "", code=255)
    assert k._forwarding("a") is None


def test_group_and_socket_readings() -> None:
    assert k._group_members("no-such-group-here") is None
    assert isinstance(k._group_members("root"), set)
    directory = _short_dir()
    path = directory / "agent.1"
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(path))
            assert path in k._agent_sockets(ME)
            assert path not in k._agent_sockets(ME + 1)
    finally:
        path.unlink(missing_ok=True)
        directory.rmdir()


def test_principals_and_revocation(clean: Clean) -> None:
    cert = clean.h.dir / "certs" / "test_agent-cert.pub"
    assert k.certificate_principals(cert) == ["agent:test_agent"]
    assert k.certificate_principals(clean.h.dir / "missing") is None
    k.run(k.plan_revoke(clean.h.host(), "test_agent", []))
    assert k.is_revoked(clean.h.dir / "revoked.krl", cert)
    assert not k.is_revoked(clean.h.dir / "revoked.krl",
                            clean.h.dir / "certs" / "jgstern-cert.pub")
