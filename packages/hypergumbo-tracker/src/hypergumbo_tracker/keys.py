# SPDX-License-Identifier: MPL-2.0
"""Root sets up and maintains the tracker's signing keys (ADR-0066 decision 11).

``htrac keys`` makes the anchor, issues each account's certificate, revokes
one, and keeps the permissions these rest on, so signed ops (``signing``) do
not depend on hand-run ``chmod`` and a hand-edited ``allowed_signers``.

WHO DOES WHAT. Each account makes its own key (``keys init``, never as
root): root never creates or reads a private key of another account. Root
(``keys setup | certify | renew | revoke``) holds the anchor and writes only
the host-protected directory of the repository's config
(``/etc/hypergumbo-tracker/<id>/``, ``protected_config``)::

    anchor/            0700  anchor, anchor.pub   (root's alone)
    allowed_signers    0644  the anchor as cert-authority for the op namespace
    certs/<acct>.pub   0644  the account's public key, as certified
    certs/<acct>-cert.pub    its certificate
    revoked.krl, revoked.krl.sig   the revocation list, signed by the anchor
    revoked/<acct>-<time>.digests  the account's ops that verified until revoked
    keys.log                one line per change; every replaced file is kept
                            beside the new one as ``<name>.<UTC time>``

Root never writes into the repository: the in-repo copies of
``allowed_signers`` and the revocation list are printed for the person to
copy and commit.

HOW A KEY SIGNS (probed on OpenSSH 9.6). ``ssh-keygen -Y sign`` signs with the
certificate only when ``-f`` names the certificate and the private key sits
beside it under its stem. ``keys init`` therefore puts a symlink
``~/.ssh/hypergumbo_tracker_ed25519-cert.pub`` to the certificate root will
issue, and points the per-user ``signing.key`` at it: the key signs as
certified as soon as root has certified it, with nothing more to copy.

READING AN ACCOUNT'S PUBLIC KEY AS ROOT would follow a symlink the account
planted (``~/.ssh/...pub -> /etc/shadow``) into a world-readable file. Root
reads it AS the account (``runuser -u <acct> -- cat``), which can read only
what the account can, and ``ssh-keygen -l`` then refuses what is not a key.

A PLAN, SHOWN OR PRINTED. Every subcommand of root's builds a list of
``Step`` (what it does, in words; the POSIX ``sh`` that does it) from the
state it reads, so running it again with nothing to change has nothing to
do. Root on a root-safe install sees the plan, confirms, and the steps run
one by one through ``/bin/sh``; otherwise the plan is printed as a script to
review and run as root. The wizard runs the tracker's code as root, so an
install another account can write would hand it root: it runs the plan only
when every module it has loaded, the interpreter, and every directory above
them are root's and writable by no other account (``install_problem``).
"""

from __future__ import annotations

import datetime
import fnmatch
import grp
import os
import pwd
import re
import shlex
import shutil
import subprocess  # nosec B404 - fixed argv; the plan's sh runs only as root on a root-safe install
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from hypergumbo_tracker.protected_config import _root, find_protected_config, legible_repo_id
from hypergumbo_tracker.signing import (
    ALLOWED_SIGNERS,
    KRL,
    KRL_SIG,
    NAMESPACE_KRL,
    NAMESPACE_OP,
    SigningError,
    user_settings_path,
)

#: The key ``keys init`` makes, under the account's ``~/.ssh/``.
KEY_NAME = "hypergumbo_tracker_ed25519"
CERTS = "certs"
ANCHOR = "anchor"
REVOKED = "revoked"
LOG = "keys.log"
#: A certificate this close to expiry is renewed by ``setup`` (and
#: reported by ``audit``).
RENEW_WITHIN = datetime.timedelta(days=30)
ROLES = ("person", "agent")
_ACCOUNT = re.compile(r"[a-z_][a-z0-9_.-]{0,31}")
_HEREDOC = "HTRAC_KEYS_EOF"


class KeysError(SigningError):
    """A refusal, said to the person running the wizard (the CLI reports a
    ``SigningError`` as a user error)."""


def _ssh_keygen() -> str:
    return shutil.which("ssh-keygen") or "ssh-keygen"


def _stamp(now: datetime.datetime) -> str:
    return now.strftime("%Y%m%dT%H%M%SZ")


def _account(name: str) -> str:
    if not _ACCOUNT.fullmatch(name):
        raise KeysError(f"{name!r} is not an account name")
    return name


# ---------------------------------------------------------------------------
# Where things are
# ---------------------------------------------------------------------------


def protected_dir(repo_root: Path, root: Path | None = None) -> Path:
    """The repository's host-protected directory: the one its config is in,
    else where ``htrac setup`` tells root to make it."""
    found = find_protected_config(repo_root, root)
    if found is not None:
        return found.parent
    return _root(root) / legible_repo_id(repo_root)


def key_path(home: Path) -> Path:
    return home / ".ssh" / KEY_NAME


def cert_link(key: Path) -> Path:
    """Where ``ssh-keygen -Y sign`` looks for the key's certificate."""
    return key.with_name(key.name + "-cert.pub")


def writers(repo_root: Path) -> list[str]:
    """The accounts that can write the repository: the owners of its
    toplevel, ``.git`` and the tracker's ops directory, and the members of
    their groups where the group can write (root left out)."""
    names: set[str] = set()
    for path in (repo_root, repo_root / ".git", repo_root / ".agent" / "tracker" / ".ops"):
        try:
            st = path.stat()
        except OSError:
            continue
        names.add(_name_of(st.st_uid))
        if st.st_mode & 0o020:
            group = grp.getgrgid(st.st_gid)
            names.update(group.gr_mem)
            names.update(p.pw_name for p in pwd.getpwall() if p.pw_gid == st.st_gid)
    names.discard("root")
    return sorted(names)


def _name_of(uid: int) -> str:
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def home_of(account: str) -> Path:
    try:
        return Path(pwd.getpwnam(account).pw_dir)
    except KeyError:
        raise KeysError(f"this host has no account {account!r}") from None


def public_key_of(account: str) -> Path:
    """Where ``keys init`` put the account's public key."""
    key = key_path(home_of(account))
    return key.with_name(key.name + ".pub")


def read_as(account: str, path: Path, *, as_root: bool) -> str:
    """``sh`` printing *path* as read by *account* (as root, through
    ``runuser``: the module docstring says why)."""
    if as_root:
        return f"runuser -u {shlex.quote(account)} -- cat {shlex.quote(str(path))}"
    return f"cat {shlex.quote(str(path))}"


def has_key(account: str) -> bool | None:
    """Whether the account has run ``keys init``; None when this account
    cannot tell (its ``~/.ssh`` is the other account's own)."""
    try:
        public_key_of(account).stat()
    except (FileNotFoundError, KeysError):
        return False
    except OSError:
        return None
    return True


def proposed_role(account: str, agent_patterns: Iterable[str]) -> str:
    """The role the config proposes: an agent when its name matches an
    ``actor_resolution.agent_usernames`` pattern, else a person."""
    return "agent" if any(fnmatch.fnmatch(account, p) for p in agent_patterns) else "person"


# ---------------------------------------------------------------------------
# The account's own key: keys init
# ---------------------------------------------------------------------------


def init(
    repo_root: Path,
    *,
    account: str,
    home: Path,
    key: Path | None = None,
    rotate: bool = False,
    environ: Mapping[str, str] | None = None,
    protected_root: Path | None = None,
    now: datetime.datetime | None = None,
) -> list[str]:
    """Make or adopt the account's key and point ``signing.key`` at the
    certificate root will issue for it; returns what was done, in lines.

    The key is made with an empty passphrase (an agent signs unattended); a
    person who wants a passphrase or an ``ssh-agent`` makes one and passes
    ``key``. ``rotate`` moves the existing default key aside first (decision
    11: rotation is a new key certified).
    """
    if os.geteuid() == 0:
        raise KeysError("keys init makes this account's own key: run it as that "
                        "account, not as root")
    now = now or datetime.datetime.now(datetime.timezone.utc)
    said: list[str] = []
    ssh = home / ".ssh"
    if key is None:
        key = key_path(home)
        if rotate and key.exists():
            for old in (key, key.with_name(key.name + ".pub")):
                old.rename(old.with_name(f"{old.name}.{_stamp(now)}"))
            said.append(f"moved the old key aside ({key.name}.{_stamp(now)})")
        if not key.exists():
            ssh.mkdir(mode=0o700, exist_ok=True)
            ssh.chmod(0o700)
            subprocess.run(  # noqa: S603  # nosec B603 - fixed argv
                [_ssh_keygen(), "-q", "-t", "ed25519", "-N", "",
                 "-C", f"{account}@hypergumbo-tracker", "-f", str(key)],
                check=True, capture_output=True, text=True,
            )
            said.append(f"made {key}")
    elif not key.is_file() or not key.with_name(key.name + ".pub").is_file():
        raise KeysError(f"{key} and {key}.pub must both exist to adopt a key")
    if key.stat().st_mode & 0o077:
        raise KeysError(f"{key} can be read by other accounts: chmod 600 {key}")

    certificate = protected_dir(repo_root, protected_root) / CERTS / f"{account}-cert.pub"
    link = cert_link(key)
    if link.is_symlink() and Path(os.readlink(link)) != certificate:
        link.unlink()
    if not link.is_symlink():
        if link.exists():
            said.append(f"kept {link}, a file, not a link to {certificate}")
        else:
            link.symlink_to(certificate)
            said.append(f"linked {link} -> {certificate}")

    settings_path = user_settings_path(environ)
    try:
        settings = yaml.safe_load(settings_path.read_text()) if settings_path.exists() else {}
    except yaml.YAMLError as e:
        raise KeysError(f"{settings_path} is not valid YAML: {e}") from e
    settings = settings if isinstance(settings, dict) else {}
    signing = settings.setdefault("signing", {})
    if not isinstance(signing, dict):
        raise KeysError(f"'signing' in {settings_path} is not a mapping")
    if signing.get("key") != str(link):
        signing["key"] = str(link)
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(yaml.safe_dump(settings, sort_keys=False))
        said.append(f"set signing.key in {settings_path}")
    said.append(f"public key: {key.with_name(key.name + '.pub').read_text().strip()}")
    said.append(f"next, as root: htrac keys certify {account} (or htrac keys setup)")
    return said


# ---------------------------------------------------------------------------
# Root's plan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Step:
    """One change: what it does, and the ``sh`` that does it."""

    says: str
    shell: str


@dataclass
class Host:
    """What a plan is built from: the protected directory, the time, and
    whether the plan's ``sh`` runs as root (it then reads an account's key
    as that account)."""

    directory: Path
    now: datetime.datetime
    as_root: bool = True

    @property
    def stamp(self) -> str:
        return _stamp(self.now)

    def path(self, *parts: str) -> str:
        return shlex.quote(str(self.directory.joinpath(*parts)))

    def logged(self, says: str, shell: str) -> Step:
        log = self.path(LOG)
        line = shlex.quote(f"{self.now.isoformat(timespec='seconds')} {says}")
        return Step(says, f"{shell}\nprintf '%s\\n' {line} >> {log}")

    def keep(self, *parts: str, move: bool = False) -> str:
        """``sh`` that keeps the file beside itself before it is replaced
        (moved, for a file the next command will not overwrite)."""
        path = self.path(*parts)
        kept = shlex.quote(f"{self.directory.joinpath(*parts)}.{self.stamp}")
        verb = "mv" if move else "cp -p"
        return f"if [ -e {path} ]; then {verb} {path} {kept}; fi"


def _write(host: Host, name: str, text: str, says: str) -> Step:
    if _HEREDOC in text:  # pragma: no cover - a config holding the delimiter
        raise KeysError(f"{name} holds {_HEREDOC}")
    target = host.path(name)
    return host.logged(says, (
        f"{host.keep(name)}\ncat > {target} <<'{_HEREDOC}'\n{text}"
        f"{'' if text.endswith(chr(10)) else chr(10)}{_HEREDOC}\nchmod 0644 {target}"
    ))


def _dirs(host: Host) -> list[Step]:
    steps = []
    for parts, mode in (((), "0755"), ((CERTS,), "0755"), ((ANCHOR,), "0700")):
        if not host.directory.joinpath(*parts).is_dir():
            path = host.path(*parts)
            steps.append(host.logged(
                f"make {host.directory.joinpath(*parts)} ({mode})",
                f"mkdir -p {path}\nchmod {mode} {path}",
            ))
    return steps


def _anchor(host: Host, brought: Path | None) -> list[Step]:
    """Make the anchor, or take one brought from elsewhere, and write its
    ``allowed_signers`` line; nothing when ``allowed_signers`` exists."""
    if (host.directory / ALLOWED_SIGNERS).is_file():
        return []
    key = host.path(ANCHOR, ANCHOR)
    if brought is None:
        made = host.logged(
            "make the anchor (anchor/anchor, root's alone)",
            f"{shlex.quote(_ssh_keygen())} -q -t ed25519 -N '' "
            f"-C {shlex.quote('hypergumbo-tracker anchor ' + host.directory.name)} -f {key}",
        )
    else:
        made = host.logged(
            f"take the anchor brought from {brought}",
            f"cp {shlex.quote(str(brought))} {key}\nchmod 0600 {key}\n"
            f"cp {shlex.quote(str(brought) + '.pub')} {key}.pub",
        )
    signers = host.path(ALLOWED_SIGNERS)
    line = host.logged(
        "write allowed_signers: the anchor, for the op namespace",
        f"{{ printf '%s' '* namespaces=\"{NAMESPACE_OP}\",cert-authority '; "
        f"cat {key}.pub; }} > {signers}\nchmod 0644 {signers}",
    )
    return [made, line]


@dataclass(frozen=True)
class Certificate:
    """A certificate to issue."""

    account: str
    role: str
    days: int

    @property
    def principal(self) -> str:
        return f"{self.role}:{self.account}"


def _certify(host: Host, cert: Certificate, *, read_key: bool) -> list[Step]:
    """Issue *cert*; with *read_key*, first copy the account's public key
    in, read as the account (the module docstring), else certify the key
    already in ``certs/``."""
    account = cert.account
    pub = host.path(CERTS, f"{account}.pub")
    steps = []
    if read_key:
        reader = read_as(account, public_key_of(account), as_root=host.as_root)
        steps.append(host.logged(
            f"copy {account}'s public key in, read as {account}",
            f"{host.keep(CERTS, account + '.pub')}\n{reader} > {pub}\n"
            f"{shlex.quote(_ssh_keygen())} -l -f {pub}\nchmod 0644 {pub}",
        ))
    serial = int(host.now.timestamp())
    expires = (host.now + datetime.timedelta(days=cert.days)).date().isoformat()
    steps.append(host.logged(
        f"certify {account} as {cert.principal} until {expires} (serial {serial})",
        f"{host.keep(CERTS, account + '-cert.pub', move=True)}\n"
        f"{shlex.quote(_ssh_keygen())} -q -s {host.path(ANCHOR, ANCHOR)} "
        f"-I {shlex.quote(account + '@' + host.directory.name)} "
        f"-n {shlex.quote(cert.principal)} -V -5m:+{cert.days}d -z {serial} {pub}\n"
        f"chmod 0644 {host.path(CERTS, account + '-cert.pub')}",
    ))
    return steps


def set_mode(config_text: str, mode: str) -> str:
    """*config_text* with ``signing.mode`` set, as a line edit so the
    config's comments and layout stay: the ``mode:`` line of a top-level
    ``signing:`` block is replaced, else one is added, else the block is."""
    lines = config_text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if line.rstrip() == "signing:":
            for j in range(i + 1, len(lines)):
                body = lines[j]
                if body.strip() and not body.startswith((" ", "\t", "#")):
                    break
                if re.match(r"\s+mode\s*:", body):
                    indent = body[: len(body) - len(body.lstrip())]
                    lines[j] = f"{indent}mode: {mode}\n"
                    return "".join(lines)
            lines.insert(i + 1, f"  mode: {mode}\n")
            return "".join(lines)
    tail = "" if config_text.endswith("\n") or not config_text else "\n"
    return f"{config_text}{tail}signing:\n  mode: {mode}\n"


def certificate_expiry(path: Path) -> datetime.datetime | None:
    """When the certificate at *path* stops being valid (UTC), from
    ``ssh-keygen -L``; None when it cannot be read or never expires."""
    try:
        out = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv
            [_ssh_keygen(), "-L", "-f", str(path)],
            check=True, capture_output=True, text=True, env={**os.environ, "TZ": "UTC"},
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    # "from X to Y", "before Y", or, with no end, "after X" and "forever".
    found = re.search(r"Valid: (?:from \S+ to|before) (\d\S+)", out)
    if found is None:
        return None
    moment = datetime.datetime.fromisoformat(found.group(1))
    return moment.replace(tzinfo=datetime.timezone.utc)


def plan_setup(
    host: Host,
    accounts: Mapping[str, str],
    *,
    config: Path,
    mode: str,
    days: int,
    anchor: Path | None = None,
) -> list[Step]:
    """Root's first setup, and every later run of it: the directories, the
    anchor and its ``allowed_signers`` line, a certificate for each account
    (name -> role) without one or within ``RENEW_WITHIN`` of expiry, and
    ``signing.mode`` in the protected *config*. Empty when nothing is to
    change."""
    steps = _dirs(host) + _anchor(host, anchor)
    for account, role in sorted(accounts.items()):
        current = host.directory / CERTS / f"{account}-cert.pub"
        expiry = certificate_expiry(current) if current.is_file() else None
        if expiry is not None and expiry - host.now > RENEW_WITHIN:
            continue
        steps += _certify(host, Certificate(_account(account), role, days), read_key=True)
    text = config.read_text()
    updated = set_mode(text, mode)
    if updated != text:
        steps.append(_write(host, config.name, updated, f"set signing.mode to {mode}"))
    return steps


def plan_certify(
    host: Host, account: str, role: str, days: int, *, renew: bool = False,
) -> list[Step]:
    """Issue a certificate for the account's key as it is now (a new key, a
    rotated one, or a new account), or with *renew* reissue it for the key
    already certified."""
    if renew and not (host.directory / CERTS / f"{account}.pub").is_file():
        raise KeysError(f"{account} has no certified key to renew: htrac keys certify {account}")
    return _certify(host, Certificate(_account(account), role, days), read_key=not renew)


def plan_revoke(host: Host, account: str, digests: list[str]) -> list[Step]:
    """Revoke the account's certified key (every certificate of it) in the
    signed revocation list, keeping *digests*, the account's ops that
    verified until now, for a person to re-attest (decision 6)."""
    pub = host.path(CERTS, f"{_account(account)}.pub")
    if not (host.directory / CERTS / f"{account}.pub").is_file():
        raise KeysError(f"{account} has no certified key to revoke")
    steps = []
    if digests:
        steps.append(_digests_step(host, account, digests))
    krl = host.path(KRL)
    update = "-u " if (host.directory / KRL).is_file() else ""
    keygen = shlex.quote(_ssh_keygen())
    steps.append(host.logged(
        f"revoke {account}'s key in revoked.krl, and sign it with the anchor",
        f"{host.keep(KRL)}\n{host.keep(KRL_SIG, move=True)}\n"
        f"{keygen} -q -k {update}-f {krl} {pub}\n"
        f"{keygen} -q -Y sign -n {NAMESPACE_KRL} -f {host.path(ANCHOR, ANCHOR)} {krl}\n"
        f"chmod 0644 {krl} {host.path(KRL_SIG)}",
    ))
    return steps


def digests_file(host: Host, account: str) -> Path:
    return host.directory / REVOKED / f"{account}-{host.stamp}.digests"


def _digests_step(host: Host, account: str, digests: list[str]) -> Step:
    path = digests_file(host, account)
    quoted = shlex.quote(str(path))
    body = "".join(f"{d}\n" for d in digests)
    return host.logged(
        f"keep the {len(digests)} op(s) of {account} that verify now, for re-attesting",
        f"mkdir -p {host.path(REVOKED)}\nchmod 0755 {host.path(REVOKED)}\n"
        f"cat > {quoted} <<'{_HEREDOC}'\n{body}{_HEREDOC}\nchmod 0644 {quoted}",
    )


# ---------------------------------------------------------------------------
# Running a plan: only as root, only from a root-safe install
# ---------------------------------------------------------------------------


def _unsafe(path: Path) -> str | None:
    st = path.stat()
    if st.st_uid != 0:
        return f"{path} is owned by {_name_of(st.st_uid)}, not root"
    if st.st_mode & 0o002:
        return f"{path} can be written by any account"
    if st.st_mode & 0o020 and st.st_gid != 0:
        return f"{path} can be written by group {grp.getgrgid(st.st_gid).gr_name}"
    return None


#: The binary this process runs. Not ``sys.executable``, which the
#: environment sets (``PYTHONEXECUTABLE``): a check of who may change the
#: interpreter must look at the one running.
SELF_EXE = Path("/proc/self/exe")


def install_problem(files: Iterable[Path] | None = None) -> str | None:
    """Why running the tracker's code as root would hand root to another
    account, or None: the first of *files* (default: every loaded module's
    file and the running interpreter) that, or a directory above which, is
    not root's or can be written by an account other than root."""
    if files is None:
        if not SELF_EXE.exists():
            return f"cannot tell which interpreter runs this ({SELF_EXE} is absent)"
        files = [SELF_EXE.resolve()] + [
            Path(f) for m in list(sys.modules.values())
            if isinstance(f := getattr(m, "__file__", None), str)
        ]
    seen: set[Path] = set()
    for file in files:
        path = Path(os.path.realpath(file))
        for part in (path, *path.parents):
            if part in seen:
                break
            seen.add(part)
            try:
                problem = _unsafe(part)
            except OSError:
                continue
            if problem is not None:
                return problem
    return None


def script(steps: list[Step]) -> str:
    """The plan as a script to review and run as root."""
    out = ["#!/bin/sh", "# htrac keys: review, then run as root (sudo sh <this file>)", "set -e"]
    for step in steps:
        out += ["", f"# {step.says}", step.shell]
    return "\n".join(out) + "\n"


def run(steps: list[Step]) -> None:
    """Run each step through ``/bin/sh -e``, stopping at the first that
    fails (``KeysError`` naming it); the log has the ones that ran."""
    for step in steps:
        done = subprocess.run(  # noqa: S603  # nosec B603 - root-safe install; the module docstring
            ["/bin/sh", "-ec", step.shell], capture_output=True, text=True, check=False,
        )
        if done.returncode != 0:
            raise KeysError(f"failed: {step.says}: {done.stderr.strip()}")


def ops_of(tracker_set: Any, account: str) -> list[tuple[str, dict[str, Any]]]:
    """Every op ``account`` wrote, as (item id, op), in every tier."""
    from hypergumbo_tracker.models import Tier
    from hypergumbo_tracker.store import _parse_ops_file

    found = []
    for tier in Tier:
        store = tracker_set._tier_stores[tier]
        for path in store._list_item_files():
            item_id = store._id_from_filename(path)
            found += [(item_id, op) for op in _parse_ops_file(path) if op.get("actor") == account]
    return found
