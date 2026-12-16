# SPDX-License-Identifier: MPL-2.0
"""``htrac keys`` (ADR-0066 decision 11), against real ``ssh-keygen`` and a
host-protected directory under ``tmp_path``.

Root cannot be had in a test, so the plan's ``sh`` runs as the test's own
account (``Host(as_root=False)``: an account's key is read with ``cat``,
not ``runuser``), and the CLI's root path is reached by making ``geteuid``
say 0 with the read swapped the same way. Two accounts, ``jgstern`` (a
person) and ``test_agent`` (an agent), have homes under ``tmp_path``.
"""

from __future__ import annotations

import datetime
import os
import pwd
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import make_test_config_dict
from test_signing import _keygen

from hypergumbo_tracker import keys as k
from hypergumbo_tracker import protected_config, signing
from hypergumbo_tracker.cli import main
from hypergumbo_tracker.models import Tier
from hypergumbo_tracker.signing import TrustRoot
from hypergumbo_tracker.trackerset import TrackerSet

#: Certificates are valid relative to the real clock (``-V -5m:+Nd``), so
#: the plans are built at the real time too.
NOW = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
ACCOUNTS = {"jgstern": "person", "test_agent": "agent"}


class Host:
    """A repository with a tracker, a protected root, and two accounts."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp = tmp_path
        self.repo = (tmp_path / "repo").resolve()
        root = self.repo / ".agent"
        for d in ("tracker/.ops", "tracker-workspace/.ops", "tracker-workspace/stealth"):
            (root / d).mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)  # noqa: S607
        text = yaml.safe_dump(make_test_config_dict(signing={"mode": "off"}))
        (root / "tracker" / "config.yaml").write_text(text)
        (root / "tracker-workspace" / "config.yaml").write_text(text)
        self.etc = tmp_path / "etc"
        monkeypatch.setattr(protected_config, "PROTECTED_ROOT", self.etc)
        self.dir = self.etc / protected_config.legible_repo_id(self.repo)
        self.dir.mkdir(parents=True)
        (self.dir / "config.yaml").write_text("# governance\n" + text)
        self.homes = {a: tmp_path / "home" / a for a in ACCOUNTS}
        for home in self.homes.values():
            home.mkdir(parents=True)
        monkeypatch.setattr(k, "home_of", self.home_of)
        # The accounts are not root (CI runs the tests as root); a test of
        # root's path makes geteuid say 0 itself.
        monkeypatch.setattr(os, "geteuid", lambda: 60001)
        self.monkeypatch = monkeypatch

    def home_of(self, account: str) -> Path:
        if account not in self.homes:
            raise k.KeysError(f"this host has no account {account!r}")
        return self.homes[account]

    def env(self, account: str) -> dict[str, str]:
        return {"XDG_CONFIG_HOME": str(self.homes[account] / ".config")}

    def init(self, account: str, **kw: Any) -> list[str]:
        return k.init(self.repo, account=account, home=self.homes[account],
                      environ=self.env(account), protected_root=self.etc, now=NOW, **kw)

    def host(self, now: datetime.datetime = NOW) -> k.Host:
        return k.Host(self.dir, now, as_root=False)

    def setup(self, mode: str = "enforce", now: datetime.datetime = NOW) -> list[k.Step]:
        return k.plan_setup(self.host(now), ACCOUNTS, config=self.dir / "config.yaml",
                            mode=mode, days=365)

    def act_as(self, account: str) -> None:
        """Write and read as *account*, with its own settings."""
        uid = 60001 if account == "jgstern" else 60000
        entry = type("E", (), {"pw_name": account, "pw_uid": uid, "pw_gid": uid,
                               "pw_dir": str(self.homes[account]), "pw_gecos": "",
                               "pw_shell": "/bin/sh"})
        self.monkeypatch.setattr(os, "getuid", lambda: uid)
        self.monkeypatch.setattr(pwd, "getpwuid", lambda _uid: entry())
        self.monkeypatch.setenv("XDG_CONFIG_HOME", self.env(account)["XDG_CONFIG_HOME"])

    def ts(self) -> TrackerSet:
        return TrackerSet(self.repo / ".agent")


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Host:
    return Host(tmp_path, monkeypatch)


def _cli(h: Host, *argv: str) -> int:
    with pytest.raises(SystemExit) as exc:
        main(["--tracker-root", str(h.repo / ".agent"), *argv])
    return int(exc.value.code)


# ---------------------------------------------------------------------------
# End to end: init, setup, a signed op verifies; renew, rotate, revoke
# ---------------------------------------------------------------------------


def test_init_and_setup_make_keys_ops_verify_against(host: Host) -> None:
    for account in ACCOUNTS:
        said = host.init(account)
        assert said[0] == f"made {k.key_path(host.homes[account])}"
    steps = host.setup()
    k.run(steps)
    d = host.dir
    assert (d / "allowed_signers").read_text().startswith(
        f'* namespaces="{signing.NAMESPACE_OP}",cert-authority ssh-ed25519 ')
    assert oct((d / "anchor").stat().st_mode & 0o777) == "0o700"
    assert "mode: enforce" in (d / "config.yaml").read_text()
    assert (d / "config.yaml").read_text().startswith("# governance\n")
    assert len((d / "keys.log").read_text().splitlines()) == len(steps)
    assert host.setup() == []  # nothing to change the second time

    host.act_as("jgstern")
    item = host.ts().add("work_item", "Signed", tier=Tier.WORKSPACE)
    host.act_as("test_agent")
    host.ts().discuss(item, "an agent's message")
    compiled = host.ts().get(item)
    assert compiled.rejected_ops == [] and len(compiled.discussion) == 1
    assert signing.find_trust_root(host.repo / ".agent" / "tracker").where == "host-protected"


def test_renew_rotate_and_revoke(host: Host) -> None:
    for account in ACCOUNTS:
        host.init(account)
    k.run(host.setup())
    host.act_as("test_agent")
    item = host.ts().add("work_item", "By the agent", tier=Tier.WORKSPACE)

    later = NOW + datetime.timedelta(days=1)
    k.run(k.plan_certify(host.host(later), "test_agent", "agent", 365, renew=True))
    certs = host.dir / "certs"
    assert (certs / f"test_agent-cert.pub.{k._stamp(later)}").is_file()

    said = host.init("test_agent", rotate=True)
    assert said[0].startswith("moved the old key aside")
    k.run(k.plan_certify(host.host(later), "test_agent", "agent", 365))
    host.ts().discuss(item, "with the new key")
    assert host.ts().get(item).rejected_ops == []  # the old key's op still verifies

    ts = host.ts()
    gate = signing.build_gate("enforce", ["sshsig"], ts._tracker_root)
    kept = [signing.payload_digest(i, op) for i, op in k.ops_of(ts, "test_agent")
            if gate.check(i, op) is None]
    assert len(kept) == 2
    revoke = k.plan_revoke(host.host(later), "test_agent", kept)
    k.run(revoke)
    compiled = host.ts().get(item)
    # The new key is revoked; the create, signed with the key rotated out,
    # is not.
    assert [r["reason"] for r in compiled.rejected_ops] == [
        "signature does not verify for agent:test_agent"]
    assert compiled.title == "By the agent" and compiled.discussion == []
    assert "-u -f" in k.plan_revoke(host.host(later), "test_agent", [])[0].shell


def test_a_revoked_accounts_ops_fail_until_a_person_reattests(
    host: Host, capsys: pytest.CaptureFixture,
) -> None:
    for account in ACCOUNTS:
        host.init(account)
    k.run(host.setup())
    host.act_as("test_agent")
    item = host.ts().add("work_item", "By the agent", tier=Tier.WORKSPACE)
    ts = host.ts()
    gate = signing.build_gate("enforce", ["sshsig"], ts._tracker_root)
    kept = [signing.payload_digest(i, op) for i, op in k.ops_of(ts, "test_agent")
            if gate.check(i, op) is None]
    k.run(k.plan_revoke(host.host(), "test_agent", kept))
    with pytest.raises(Exception, match="create op rejected"):
        host.ts().get(item)

    host.act_as("jgstern")
    assert _cli(host, "signing", "adopt", "--digests",
                str(k.digests_file(host.host(), "test_agent"))) == 0
    out = capsys.readouterr().out
    assert "a manifest of 1 op(s) in 1 item(s)" in out and "0 of the file's are not here" in out
    assert host.ts().get(item).title == "By the agent"


# ---------------------------------------------------------------------------
# The CLI: printing, refusing, asking
# ---------------------------------------------------------------------------


@pytest.fixture()
def cli_host(host: Host, monkeypatch: pytest.MonkeyPatch) -> Host:
    monkeypatch.setattr(k, "writers", lambda repo: ["jgstern", "nokey", "test_agent"])
    monkeypatch.setattr(k, "has_key", lambda a: {"nokey": False, "test_agent": None}.get(a, True))
    return host


def _as_root(monkeypatch: pytest.MonkeyPatch, problem: str | None = None) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(k, "install_problem", lambda: problem)
    monkeypatch.setattr(k, "read_as", lambda a, p, as_root: f"cat {p}")


def test_setup_prints_a_script_when_not_root(
    cli_host: Host, capsys: pytest.CaptureFixture,
) -> None:
    assert _cli(cli_host, "keys", "setup") == 0
    captured = capsys.readouterr()
    assert "not running as root" in captured.err
    assert "skipped nokey: no key yet" in captured.out
    assert "test_agent: can write the repository; certified as agent:test_agent" in captured.out
    assert captured.out.count("runuser -u ") == 2
    assert "#!/bin/sh" in captured.out and "htrac signing adopt" in captured.out
    assert not (cli_host.dir / "allowed_signers").exists()


def test_root_on_an_unsafe_install_prints(
    cli_host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    _as_root(monkeypatch, problem="/x is owned by someone, not root")
    assert _cli(cli_host, "keys", "certify", "jgstern") == 0
    captured = capsys.readouterr()
    assert "refusing to run as root: /x is owned by someone" in captured.err
    assert "certify jgstern as person:jgstern" in captured.out


def test_root_runs_after_asking(
    cli_host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    for account in ACCOUNTS:
        cli_host.init(account)
    _as_root(monkeypatch)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert _cli(cli_host, "keys", "setup") == 1
    assert "Nothing changed." in capsys.readouterr().out
    assert not (cli_host.dir / "allowed_signers").exists()

    def eof(prompt: str) -> str:
        raise EOFError
    monkeypatch.setattr("builtins.input", eof)
    assert _cli(cli_host, "keys", "setup") == 1

    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    assert _cli(cli_host, "keys", "setup", "--mode", "warn") == 0
    out = capsys.readouterr().out
    assert "1. make " in out and "keys.log has a line for each change" in out
    assert (cli_host.dir / "allowed_signers").is_file()
    assert _cli(cli_host, "keys", "setup", "--mode", "warn", "--yes") == 0
    assert "Nothing to change." in capsys.readouterr().out
    assert _cli(cli_host, "keys", "renew", "test_agent", "--yes") == 0


def test_revoke_through_the_cli(
    cli_host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    for account in ACCOUNTS:
        cli_host.init(account)
    k.run(cli_host.setup())
    cli_host.act_as("test_agent")
    item = cli_host.ts().add("work_item", "By the agent", tier=Tier.WORKSPACE)
    _as_root(monkeypatch)
    assert _cli(cli_host, "keys", "revoke", "test_agent", "--yes") == 0
    out = capsys.readouterr().out
    assert "test_agent wrote 1 op(s); 1 verify now" in out
    assert f"  {item}: 1 op(s)" in out
    assert "htrac signing adopt --digests " in out and "revoked.krl.sig" in out


def test_revoke_with_no_ops(
    cli_host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    for account in ACCOUNTS:
        cli_host.init(account)
    k.run(cli_host.setup())
    assert _cli(cli_host, "keys", "revoke", "test_agent", "--print") == 0
    out = capsys.readouterr().out
    assert "0 verify now" in out and "--digests" not in out


def test_refusals(
    cli_host: Host, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    assert _cli(cli_host, "keys", "renew", "jgstern") == 1
    assert "jgstern has no certified key to renew" in capsys.readouterr().err
    assert _cli(cli_host, "keys", "revoke", "jgstern") == 1
    assert "no certified key to revoke" in capsys.readouterr().err
    (cli_host.dir / "config.yaml").unlink()
    (cli_host.dir).rmdir()
    monkeypatch.setattr(protected_config, "PROTECTED_ROOT", tmp_path / "none")
    assert _cli(cli_host, "keys", "setup") == 1
    assert "does not exist: run 'htrac setup'" in capsys.readouterr().err


def test_outside_a_git_repository(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    from test_signing import _signing_tracker

    root = _signing_tracker(tmp_path, "off")
    with pytest.raises(SystemExit) as exc:
        main(["--tracker-root", str(root), "keys", "setup"])
    assert exc.value.code == 1
    assert "needs the tracker to be in a git repository" in capsys.readouterr().err


def test_keys_init_through_the_cli(
    host: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
) -> None:
    host.act_as("jgstern")
    monkeypatch.setenv("HOME", str(host.homes["jgstern"]))
    assert _cli(host, "keys", "init") == 0
    out = capsys.readouterr().out
    assert "public key: ssh-ed25519 " in out and "next, as root: htrac keys certify" in out
    mine = k.key_path(host.homes["jgstern"])
    assert _cli(host, "keys", "init", "--key", str(mine)) == 0


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------


class TestInit:
    def test_not_as_root(self, host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(os, "geteuid", lambda: 0)
        with pytest.raises(k.KeysError, match="not as root"):
            host.init("jgstern")

    def test_adopting_a_key_needs_both_halves(self, host: Host) -> None:
        with pytest.raises(k.KeysError, match="must both exist"):
            host.init("jgstern", key=host.tmp / "missing")

    def test_a_key_others_can_read(self, host: Host) -> None:
        key = host.tmp / "mine"
        _keygen("-t", "ed25519", "-N", "", "-f", str(key))
        key.chmod(0o644)
        with pytest.raises(k.KeysError, match="can be read by other accounts"):
            host.init("jgstern", key=key)

    def test_adopting_links_and_sets(self, host: Host) -> None:
        key = host.tmp / "mine"
        _keygen("-t", "ed25519", "-N", "", "-f", str(key))
        said = host.init("jgstern", key=key)
        assert said[0].startswith(f"linked {key}-cert.pub -> ")
        assert host.init("jgstern", key=key)[0].startswith("public key:")

    def test_a_link_elsewhere_is_replaced_and_a_file_kept(self, host: Host) -> None:
        host.init("jgstern")
        link = k.cert_link(k.key_path(host.homes["jgstern"]))
        link.unlink()
        link.symlink_to("/elsewhere")
        assert any(s.startswith("linked") for s in host.init("jgstern"))
        link.unlink()
        link.write_text("a certificate got by hand")
        assert any(s.startswith("kept") for s in host.init("jgstern"))

    def test_settings_that_are_not_a_mapping(self, host: Host) -> None:
        settings = signing.user_settings_path(host.env("jgstern"))
        settings.parent.mkdir(parents=True)
        settings.write_text("[unclosed")
        with pytest.raises(k.KeysError, match="not valid YAML"):
            host.init("jgstern")
        settings.write_text("signing: 3\n")
        with pytest.raises(k.KeysError, match="is not a mapping"):
            host.init("jgstern")
        settings.write_text("- a list\n")
        host.init("jgstern")
        assert yaml.safe_load(settings.read_text())["signing"]["key"].endswith("-cert.pub")


# ---------------------------------------------------------------------------
# The pieces
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("before", "after"), [
    ("a: 1\nsigning:\n  mode: off\n  accepted: [sshsig]\nb: 2\n",
     "a: 1\nsigning:\n  mode: enforce\n  accepted: [sshsig]\nb: 2\n"),
    ("signing:\n  accepted: [sshsig]\nb: 2\n",
     "signing:\n  mode: enforce\n  accepted: [sshsig]\nb: 2\n"),
    ("signing:\n  # note\n\n  accepted: [x]\nb: 2\n",
     "signing:\n  mode: enforce\n  # note\n\n  accepted: [x]\nb: 2\n"),
    ("a: 1\n", "a: 1\nsigning:\n  mode: enforce\n"),
    ("a: 1", "a: 1\nsigning:\n  mode: enforce\n"),
    ("", "signing:\n  mode: enforce\n"),
])
def test_set_mode(before: str, after: str) -> None:
    assert k.set_mode(before, "enforce") == after
    assert yaml.safe_load(after)["signing"]["mode"] == "enforce"


def test_certificate_expiry(tmp_path: Path) -> None:
    _keygen("-t", "ed25519", "-N", "", "-f", str(tmp_path / "ca"))
    _keygen("-t", "ed25519", "-N", "", "-f", str(tmp_path / "u"))
    _keygen("-s", str(tmp_path / "ca"), "-I", "u", "-n", "p", "-V", "20200101:20300101",
            str(tmp_path / "u.pub"))
    # -V reads its dates in the signer's local time; -L is read in UTC.
    expiry = k.certificate_expiry(tmp_path / "u-cert.pub")
    assert expiry is not None and abs(expiry - datetime.datetime(
        2030, 1, 1, tzinfo=datetime.timezone.utc)) <= datetime.timedelta(hours=14)
    _keygen("-s", str(tmp_path / "ca"), "-I", "u", "-n", "p", "-V", "20200101:forever",
            str(tmp_path / "u.pub"))
    assert k.certificate_expiry(tmp_path / "u-cert.pub") is None  # "after X"
    _keygen("-s", str(tmp_path / "ca"), "-I", "u", "-n", "p", "-V", "always:20300101",
            str(tmp_path / "u.pub"))
    before = k.certificate_expiry(tmp_path / "u-cert.pub")  # "before Y"
    assert before is not None and before.year in (2029, 2030)
    _keygen("-s", str(tmp_path / "ca"), "-I", "u", "-n", "p", str(tmp_path / "u.pub"))
    assert k.certificate_expiry(tmp_path / "u-cert.pub") is None  # "Valid: forever"
    assert k.certificate_expiry(tmp_path / "missing") is None
    assert k.certificate_expiry(tmp_path / "u.pub") is None  # a key, not a certificate


def test_a_certificate_near_expiry_is_renewed_by_setup(host: Host) -> None:
    for account in ACCOUNTS:
        host.init(account)
    k.run(host.setup())
    expiry = k.certificate_expiry(host.dir / "certs" / "jgstern-cert.pub")
    assert expiry is not None
    steps = host.setup(now=expiry - datetime.timedelta(days=25))
    assert [s.says.split(" as ")[0] for s in steps if s.says.startswith("certify")] == [
        "certify jgstern", "certify test_agent"]


def test_a_brought_anchor(host: Host) -> None:
    _keygen("-t", "ed25519", "-N", "", "-f", str(host.tmp / "brought"))
    for account in ACCOUNTS:
        host.init(account)
    k.run(k.plan_setup(host.host(), ACCOUNTS, config=host.dir / "config.yaml",
                       mode="warn", days=30, anchor=host.tmp / "brought"))
    assert (host.dir / "anchor" / "anchor.pub").read_text() == (
        host.tmp / "brought.pub").read_text()


def test_writers_and_roles(tmp_path: Path) -> None:
    me = pwd.getpwuid(os.geteuid()).pw_name
    repo = tmp_path / "r"
    (repo / ".git").mkdir(parents=True)
    assert k.writers(repo) == ([] if me == "root" else [me])  # root is never a writer
    repo.chmod(0o775)
    import grp

    group = grp.getgrgid(repo.stat().st_gid)
    assert set(k.writers(repo)) >= ({me} | set(group.gr_mem)) - {"root"}
    assert "root" not in k.writers(repo)
    assert k.proposed_role("x_agent", ["*_agent"]) == "agent"
    assert k.proposed_role("alice", ["*_agent"]) == "person"
    assert k._name_of(4_000_000_000) == "4000000000"


def test_accounts_and_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(k.KeysError, match="no account"):
        k.home_of("no-such-account-here")
    assert k.has_key("no-such-account-here") is False
    with pytest.raises(k.KeysError, match="is not an account name"):
        k._account("Bad Name")
    monkeypatch.setattr(k, "home_of", lambda a: tmp_path)
    assert k.has_key("a") is False
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / f"{k.KEY_NAME}.pub").write_text("k")
    assert k.has_key("a") is True
    class Unreadable:
        def stat(self) -> None:
            raise PermissionError

    monkeypatch.setattr(k, "public_key_of", lambda a: Unreadable())
    assert k.has_key("a") is None
    assert k.read_as("a", Path("/p q"), as_root=True) == "runuser -u a -- cat '/p q'"


def test_install_problem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # tmp_path is under the system temp directory, which any account can
    # write, whichever account runs the tests (CI runs them as root).
    mine = tmp_path / "f"
    mine.write_text("")
    assert k.install_problem([mine]) is not None
    assert k.install_problem([tmp_path / "gone"]) is not None
    keygen = Path(k._ssh_keygen())
    if keygen.is_absolute():
        assert k.install_problem([keygen]) is None
    assert k.install_problem([Path("/tmp")]) == "/tmp can be written by any account"
    found = k.install_problem()  # this process's modules: a checkout, or root's own
    assert found is None or isinstance(found, str)
    monkeypatch.setattr(k, "SELF_EXE", tmp_path / "no-proc")
    assert k.install_problem() == f"cannot tell which interpreter runs this ({tmp_path / 'no-proc'} is absent)"

    class Stat:
        def __init__(self, mode: int, gid: int, uid: int) -> None:
            self.st_uid, self.st_mode, self.st_gid = uid, mode, gid

    class Fake:
        def __init__(self, mode: int, gid: int, uid: int = 0) -> None:
            self.s = Stat(mode, gid, uid)

        def stat(self) -> Stat:
            return self.s

        def __str__(self) -> str:
            return "/fake"
    import grp

    other = next(g.gr_gid for g in grp.getgrall() if g.gr_gid != 0)
    assert k._unsafe(Fake(0o775, other)).startswith("/fake can be written by group")
    assert k._unsafe(Fake(0o775, 0)) is None
    owner = next(p for p in pwd.getpwall() if p.pw_uid != 0)
    assert k._unsafe(Fake(0o755, 0, owner.pw_uid)) == f"/fake is owned by {owner.pw_name}, not root"


def test_run_stops_at_a_failure(tmp_path: Path) -> None:
    with pytest.raises(k.KeysError, match="failed: second"):
        k.run([k.Step("first", f"touch {tmp_path}/one"), k.Step("second", "false"),
               k.Step("third", f"touch {tmp_path}/three")])
    assert (tmp_path / "one").exists() and not (tmp_path / "three").exists()


def test_script() -> None:
    text = k.script([k.Step("does a", "echo a")])
    assert text.startswith("#!/bin/sh\n") and "set -e" in text and "# does a\necho a\n" in text


def test_the_trust_root_setup_writes_is_the_one_verify_reads(host: Host) -> None:
    for account in ACCOUNTS:
        host.init(account)
    k.run(host.setup())
    trust = TrustRoot(host.dir / "allowed_signers")
    key = signing.user_signing_key(host.env("jgstern"))
    # Dated when it is signed: ssh-keygen dates the certificate from the real
    # clock (valid from five minutes before it was issued), and NOW is fixed
    # when this module is imported, which in a long session is more than
    # five minutes before this test runs.
    signed_at = datetime.datetime.now(datetime.timezone.utc)
    op = {"op": "update", "at": signed_at.strftime("%Y-%m-%dT%H:%M:%SZ"), "by": "human",
          "actor": "jgstern", "clock": 2, "nonce": "n"}
    op["sig"] = signing.sign_op("WI-a", op, key)
    assert signing.verify_op("WI-a", op, trust).ok
