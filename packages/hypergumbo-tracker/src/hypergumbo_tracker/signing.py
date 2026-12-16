# SPDX-License-Identifier: MPL-2.0
"""Signing and verifying tracker ops (ADR-0066).

An op is signed by the account that wrote it, with that account's SSH key,
which root's **anchor** key has certified with the principal
``person:<account>`` or ``agent:<account>`` (ADR-0066 decision 3). A verifier
trusts the anchor and nothing else, through one ``allowed_signers`` line
(``* namespaces="hypergumbo-tracker-op",cert-authority <anchor>``).

What is signed (decision 2): ``canonical_payload``, JSON with sorted keys and
no insignificant whitespace over the payload version, the item ID (the op
does not hold it; it comes from the file) and every field of the op except
``sig``. The values are the ones the ops parser reads back, so YAML layout,
key order and the per-line nonce comments do not change the payload; writers
therefore sign the op as it reads back after serialization, never the dict
they built (``store.seal_op`` does this for every item writer).

Where trust and keys come from: ``find_trust_root`` reads the anchors where
the config is read, the host-protected directory when the host has one (and
then nowhere else), else ``.agent/tracker/allowed_signers``; a revocation
list beside them counts only with the anchor's signature over it, and an
unsigned or altered one raises ``TrustError`` rather than being skipped,
since skipping it would un-revoke every key it names. The account's own key
is ``signing.key`` in the user's settings (``user_signing_key``), never the
repository's config (decision 4).

Reading (decisions 5, 8 and 9): ``OpGate`` is what ``compile_ops`` consults.
An op passes when a manifest a person signed lists its payload digest
(``load_manifests``; ``htrac signing adopt`` writes one), whatever its
signature, which is how the ops of a revoked certificate are kept. Otherwise
it passes when its signature of an accepted scheme verifies (remembered in
``VerifiedCache``). With no usable trust root every op fails, with the reason.
Under ``warn`` a failing op is still applied and reported. Under ``enforce``
it is not applied.

The ``sig`` field holds one or more ``<scheme>:<body>`` entries separated by
spaces (decision 13). The scheme here is ``sshsig``: the body is the armored
SSH signature with its BEGIN/END lines removed and its lines joined. Which
schemes count is the caller's policy (``accepted``); an entry of a scheme not
accepted is ignored, so an op can carry an old and a new signature while a
repository moves between them.

A signature verifies for an op when ``ssh-keygen -Y verify`` accepts it
against the trust root with the principal the op's ``by`` and ``actor`` name
(``principal``), at the op's signed ``at`` (``-Overify-time``, so a
certificate expired since then still verifies the ops it signed in time),
and, when a revocation list is given, with no revoked key on the way.

Why a subprocess: OpenSSH is the tool git uses for SSH commit signing, it is
already on the hosts the tracker runs on, it talks to ``ssh-agent`` (so the
tracker never reads a private key), and it brings no new dependency. It costs
about 3.5 ms a call (decision 5 caches verified ops). Tested with OpenSSH 9.6.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
import subprocess  # nosec B404 — ssh-keygen is how ops are signed (ADR-0066)
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any, Protocol

import yaml

from hypergumbo_tracker.models import config_source, is_person

NAMESPACE_OP = "hypergumbo-tracker-op"
NAMESPACE_KRL = "hypergumbo-tracker-krl"
NAMESPACE_MANIFEST = "hypergumbo-tracker-manifest"
PAYLOAD_VERSION = "hypergumbo-tracker-op/1"
MANIFEST_VERSION = "hypergumbo-tracker-manifest/1"
#: Where manifests live, in the repository's ``.agent/tracker/``: committed
#: and shared, since only a key root certified for a person can sign one.
MANIFESTS = "manifests"
SIG_FIELD = "sig"
SSHSIG = "sshsig"

_ARMOR_BEGIN = "-----BEGIN SSH SIGNATURE-----"
_ARMOR_END = "-----END SSH SIGNATURE-----"
_TIMEOUT_S = 30


class TrustError(Exception):
    """The trust root cannot be used as found: a revocation list whose
    signature does not verify. Verification fails closed on it, because
    ignoring the list would un-revoke every key it names."""


class SigningError(Exception):
    """Signing could not be done: no ``ssh-keygen``, no usable key, or the
    tool failed. Never raised for a signature that merely fails to verify
    (that is a ``Verdict``)."""


def _jsonable(value: object) -> object:
    """Values YAML can produce that JSON cannot hold: dates and times, as
    ISO 8601 (an unquoted ``at`` in a hand-written op parses as a datetime)."""
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.isoformat()
    raise TypeError(f"not representable in a signed payload: {type(value).__name__}")


def canonical_payload(item_id: str, op: Mapping[str, Any]) -> bytes:
    """The bytes an op's signature covers (ADR-0066 decision 2)."""
    body = {k: v for k, v in op.items() if k != SIG_FIELD}
    doc = {"v": PAYLOAD_VERSION, "item": item_id, "op": body}
    return json.dumps(
        doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        default=_jsonable,
    ).encode("utf-8")


def principal(by: object, actor: object) -> str:
    """The certificate principal an op must be signed under: its role and
    account (``person:alice``, ``agent:alice_agent``)."""
    role = "person" if is_person(by) else "agent"
    return f"{role}:{actor}"


def parse_sig(value: object) -> list[tuple[str, str]]:
    """``[(scheme, body), ...]`` from a ``sig`` field; entries without a
    scheme prefix, and a field that is not a string, give nothing."""
    if not isinstance(value, str):
        return []
    entries = []
    for token in value.split():
        scheme, sep, body = token.partition(":")
        if sep and scheme and body:
            entries.append((scheme, body))
    return entries


def format_sig(entries: Iterable[tuple[str, str]]) -> str:
    return " ".join(f"{scheme}:{body}" for scheme, body in entries)


def verify_time(at: object) -> str | None:
    """An op's ``at`` as ``ssh-keygen``'s ``-Overify-time`` (UTC,
    ``YYYYMMDDHHMMSSZ``), or None when it does not parse (the signature is
    then checked at the present time, which is stricter for an expired
    certificate)."""
    if isinstance(at, datetime.datetime):
        moment = at
    elif isinstance(at, str):
        try:
            moment = datetime.datetime.fromisoformat(at.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment.astimezone(datetime.timezone.utc).strftime("%Y%m%d%H%M%SZ")


@dataclass(frozen=True)
class SigningKey:
    """What an account signs with: the certificate root issued for its key.

    ``ssh-keygen`` finds the private key beside the certificate (the same
    path without ``-cert.pub``) or in ``ssh-agent``; the tracker never reads
    it.
    """

    certificate: Path


@dataclass(frozen=True)
class TrustRoot:
    """What a verifier trusts: an ``allowed_signers`` file holding the
    anchors, and the revocation list in force, if any."""

    allowed_signers: Path
    krl: Path | None = None


@dataclass(frozen=True)
class Verdict:
    ok: bool
    reason: str


class Scheme(Protocol):
    """A signature scheme (ADR-0066 decision 13): named, and swappable."""

    name: str

    def sign(self, payload: bytes, key: SigningKey, namespace: str) -> str:
        """The signature body for ``sig``, with no spaces."""
        ...  # pragma: no cover

    def verify(
        self, payload: bytes, body: str, *, trust: TrustRoot, principal: str,
        namespace: str, at: str | None,
    ) -> bool:
        ...  # pragma: no cover


def _ssh_keygen() -> str:
    path = shutil.which("ssh-keygen")
    if path is None:
        raise SigningError("ssh-keygen not found: signing needs OpenSSH")
    return path


def _armor(body: str) -> str:
    lines = [body[i:i + 70] for i in range(0, len(body), 70)]
    return "\n".join([_ARMOR_BEGIN, *lines, _ARMOR_END]) + "\n"


def _unarmor(text: str) -> str:
    return "".join(
        line.strip() for line in text.splitlines()
        if line.strip() and not line.startswith("-----")
    )


class SshSig:
    """``ssh-keygen -Y sign`` / ``-Y verify``."""

    name = SSHSIG

    def sign(self, payload: bytes, key: SigningKey, namespace: str) -> str:
        proc = subprocess.run(  # noqa: S603  # nosec B603 — fixed argv, no shell
            [_ssh_keygen(), "-q", "-Y", "sign", "-n", namespace,
             "-f", str(key.certificate)],
            input=payload, capture_output=True, timeout=_TIMEOUT_S,
            check=False,
        )
        if proc.returncode != 0:
            detail = proc.stderr.decode(errors="replace").strip()
            raise SigningError(
                f"ssh-keygen could not sign with {key.certificate}: {detail}"
            )
        return _unarmor(proc.stdout.decode())

    def verify(
        self, payload: bytes, body: str, *, trust: TrustRoot, principal: str,
        namespace: str, at: str | None,
    ) -> bool:
        argv = [_ssh_keygen(), "-Y", "verify", "-f", str(trust.allowed_signers),
                "-I", principal, "-n", namespace]
        if trust.krl is not None:
            argv += ["-r", str(trust.krl)]
        if at is not None:
            argv.append(f"-Overify-time={at}")
        with tempfile.TemporaryDirectory(prefix="htrac-verify-") as tmp:
            sig_path = Path(tmp) / "op.sig"
            sig_path.write_text(_armor(body))
            proc = subprocess.run(  # noqa: S603  # nosec B603 — fixed argv, no shell
                [*argv, "-s", str(sig_path)],
                input=payload, capture_output=True, timeout=_TIMEOUT_S,
                check=False,
            )
        return proc.returncode == 0


SCHEMES: dict[str, Scheme] = {SSHSIG: SshSig()}


def sign_op(
    item_id: str, op: Mapping[str, Any], key: SigningKey, *, scheme: str = SSHSIG,
) -> str:
    """The ``sig`` value for *op* in *item_id*, signed by *key*."""
    impl = SCHEMES[scheme]
    body = impl.sign(canonical_payload(item_id, op), key, NAMESPACE_OP)
    return format_sig([(scheme, body)])


def verify_op(
    item_id: str, op: Mapping[str, Any], trust: TrustRoot, *,
    accepted: Iterable[str] = (SSHSIG,),
) -> Verdict:
    """Whether *op* carries a signature of an accepted scheme that verifies
    for the principal its ``by`` and ``actor`` name, at its ``at``."""
    entries = parse_sig(op.get(SIG_FIELD))
    if not entries:
        return Verdict(False, "unsigned")
    accepted = set(accepted)
    usable = [(s, b) for s, b in entries if s in accepted and s in SCHEMES]
    if not usable:
        return Verdict(False, "no signature of an accepted scheme")
    who = principal(op.get("by"), op.get("actor"))
    payload = canonical_payload(item_id, op)
    at = verify_time(op.get("at"))
    for scheme, body in usable:
        if SCHEMES[scheme].verify(
            payload, body, trust=trust, principal=who,
            namespace=NAMESPACE_OP, at=at,
        ):
            return Verdict(True, f"signed by {who}")
    return Verdict(False, f"signature does not verify for {who}")


#: The file name of the anchors, in the host-protected directory and in-repo.
ALLOWED_SIGNERS = "allowed_signers"
#: The revocation list, and the anchor's signature over it, beside it.
KRL = "revoked.krl"
KRL_SIG = "revoked.krl.sig"


@dataclass(frozen=True)
class TrustSource:
    """A trust root and where it was read from: ``host-protected`` (root's
    directory under ``/etc``) or ``in-repo`` (``.agent/tracker/``, which any
    account that writes the repository can change; ADR-0066 decision 3)."""

    root: TrustRoot
    where: str


def anchor_keys(allowed_signers: Path) -> list[str]:
    """The public keys (``<type> <base64>``) of the ``cert-authority`` lines."""
    keys = []
    for line in allowed_signers.read_text().splitlines():
        fields = line.split()
        if len(fields) >= 4 and "cert-authority" in fields[1]:
            keys.append(f"{fields[2]} {fields[3]}")
    return keys


def _verified_krl(directory: Path, allowed_signers: Path) -> Path | None:
    """The directory's revocation list when its signature verifies against
    one of the anchors; None when there is none; ``TrustError`` when there is
    one that is unsigned or whose signature does not verify."""
    krl = directory / KRL
    if not krl.is_file():
        return None
    sig = directory / KRL_SIG
    if not sig.is_file():
        raise TrustError(f"{krl} has no signature ({KRL_SIG}); refusing it")
    payload = krl.read_bytes()
    body = _unarmor(sig.read_text())
    with tempfile.TemporaryDirectory(prefix="htrac-krl-") as tmp:
        anchors = Path(tmp) / ALLOWED_SIGNERS
        anchors.write_text("".join(
            f'anchor namespaces="{NAMESPACE_KRL}" {key}\n'
            for key in anchor_keys(allowed_signers)
        ))
        ok = SshSig().verify(
            payload, body, trust=TrustRoot(anchors), principal="anchor",
            namespace=NAMESPACE_KRL, at=None,
        )
    if not ok:
        raise TrustError(f"{krl}'s signature does not verify against the anchors")
    return krl


def find_trust_root(
    tracker_dir: Path, *, protected_root: Path | None = None,
) -> TrustSource | None:
    """The anchors to verify against, read where the config is read.

    The host-protected directory when ``config_source`` chose the protected
    config (and then only there: an in-repo copy on a protected host is never
    read), else ``<tracker_dir>/allowed_signers``; None when the chosen place
    has none.
    """
    from hypergumbo_tracker.models import _is_protected_source

    source = config_source(tracker_dir, protected_root=protected_root)
    if _is_protected_source(source, protected_root):
        assert source is not None
        directory, where = source.parent, "host-protected"
    else:
        directory, where = tracker_dir, "in-repo"
    allowed = directory / ALLOWED_SIGNERS
    if not allowed.is_file():
        return None
    return TrustSource(
        TrustRoot(allowed, krl=_verified_krl(directory, allowed)), where,
    )


# ---------------------------------------------------------------------------
# The account's own key (ADR-0066 decision 4)
# ---------------------------------------------------------------------------

#: The per-user settings file, under ``$XDG_CONFIG_HOME`` (default
#: ``~/.config``): the user's own, never the repository's config.
USER_SETTINGS = Path("hypergumbo-tracker") / "config.yaml"


def user_settings_path(environ: Mapping[str, str] | None = None) -> Path:
    """``$XDG_CONFIG_HOME/hypergumbo-tracker/config.yaml``."""
    env = os.environ if environ is None else environ
    base = env.get("XDG_CONFIG_HOME") or str(Path(env.get("HOME", "~")) / ".config")
    return Path(base).expanduser() / USER_SETTINGS


def user_signing_key(environ: Mapping[str, str] | None = None) -> SigningKey | None:
    """The certificate named by ``signing.key`` in the user's settings, or
    None when the file or the key is absent. The private key sits beside the
    certificate or is loaded in ``ssh-agent``; ``ssh-keygen`` finds it either
    way. ``SigningError`` when the setting is there but unusable."""
    path = user_settings_path(environ)
    if not path.is_file():
        return None
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise SigningError(f"{path}: not valid YAML: {e}") from e
    section = raw.get("signing") if isinstance(raw, dict) else None
    if section is None:
        return None
    value = section.get("key") if isinstance(section, dict) else None
    if not isinstance(value, str) or not value:
        raise SigningError(f"{path}: 'signing.key' must name a certificate file")
    cert = Path(value).expanduser()
    if not cert.is_file():
        raise SigningError(f"{path}: 'signing.key' names {cert}, which does not exist")
    return SigningKey(cert)


# ---------------------------------------------------------------------------
# Verification at read (decisions 5 and 8)
# ---------------------------------------------------------------------------

#: The verified-ops cache's file name, in the user's state directory for
#: the clone (beside ``read_state.json`` and the TUI preferences).
VERIFIED_CACHE = "verified_ops"


def payload_digest(item_id: str, op: Mapping[str, Any]) -> str:
    """SHA-256 of the canonical payload, hex: an op's identity in the
    verification cache (and, later, in manifests)."""
    return hashlib.sha256(canonical_payload(item_id, op)).hexdigest()


def verified_cache_path(
    tracker_root: Path, environ: Mapping[str, str] | None = None,
) -> Path:
    """``$XDG_STATE_HOME/hypergumbo-tracker/<repo-id>/verified_ops``."""
    from hypergumbo_tracker import journal, user_state

    toplevel = user_state.clone_toplevel(tracker_root)
    return (
        user_state.xdg_state_home(environ) / "hypergumbo-tracker"
        / journal._repo_id(toplevel) / VERIFIED_CACHE
    )


class VerifiedCache:
    """Ops already verified, one key per line; only successes are kept.

    A key is the SHA-256 of the gate's fingerprint (mode, accepted schemes,
    anchors, revocation list), the op's payload digest and its ``sig``, so a
    changed anchor or revocation list misses every key and each op is
    checked again. Best effort: an unreadable or unwritable file means ops
    are verified again, never that they pass.
    """

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._keys: set[str] | None = None

    def _loaded(self) -> set[str]:
        if self._keys is None:
            self._keys = set()
            if self._path is not None:
                try:
                    self._keys.update(self._path.read_text().split())
                except OSError:
                    pass
        return self._keys

    def __contains__(self, key: object) -> bool:
        return key in self._loaded()

    def add(self, key: str) -> None:
        self._loaded().add(key)
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a") as f:
                f.write(key + "\n")
        except OSError:
            pass


@dataclass
class OpGate:
    """What every compile of an item consults before it applies an op.

    ``mode`` is ``warn`` or ``enforce`` (``off`` builds no gate). ``trust``
    is None when there is nothing to verify against, and ``problem`` says
    why; every op then fails with that reason, so a missing or refused
    trust root is reported (``warn``) or blocks (``enforce``), never passed.
    """

    mode: str
    accepted: tuple[str, ...]
    trust: TrustRoot | None
    problem: str
    cache: VerifiedCache
    #: Payload digests from the manifests a person signed (decision 9).
    manifested: frozenset[str] = frozenset()
    #: Manifests found but not used, each with why.
    manifest_problems: tuple[str, ...] = ()

    @cached_property
    def fingerprint(self) -> str:
        """Digest of everything a verdict depends on besides the op."""
        h = hashlib.sha256()
        h.update(f"{self.mode}\0{' '.join(self.accepted)}\0".encode())
        if self.trust is None:
            h.update(b"no trust\0" + self.problem.encode())
        else:
            h.update(self.trust.allowed_signers.read_bytes() + b"\0")
            if self.trust.krl is not None:
                h.update(self.trust.krl.read_bytes())
        h.update(b"\0manifested\0" + "\n".join(sorted(self.manifested)).encode())
        return h.hexdigest()

    def check(self, item_id: str, op: Mapping[str, Any]) -> str | None:
        """None when *op* verifies, else the reason it does not."""
        if self.trust is None:
            return self.problem
        digest = payload_digest(item_id, op)
        if digest in self.manifested:
            # A person signed a manifest naming this exact payload
            # (decisions 6 and 9): it is applied whatever its signature,
            # which is how the ops of a revoked certificate are kept. What
            # a manifest lists is the person's choice: plain ``signing
            # adopt`` lists only ops with no accepted signature.
            return None
        sig = op.get(SIG_FIELD)
        if not any(scheme in self.accepted for scheme, _ in parse_sig(sig)):
            return "unsigned" if not sig else "no signature of an accepted scheme"
        key = hashlib.sha256(f"{self.fingerprint}\0{digest}\0{sig}".encode()).hexdigest()
        if key in self.cache:
            return None
        verdict = verify_op(item_id, op, self.trust, accepted=self.accepted)
        if not verdict.ok:
            return verdict.reason
        self.cache.add(key)
        return None

    def screen(
        self, item_id: str, ops: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """``(ops to apply, rejections)``. Under ``warn`` every op is
        applied and the failures are reported; under ``enforce`` a failing
        op is not applied (decision 8). A rejection names the op by type,
        ``at``, ``actor`` and ``nonce``, with the reason."""
        applied: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        for op in ops:
            reason = self.check(item_id, op)
            if reason is not None:
                rejected.append({
                    "op": op.get("op"), "at": str(op.get("at", "")),
                    "actor": op.get("actor"), "nonce": op.get("nonce"),
                    "reason": reason,
                })
                if self.mode != "warn":
                    continue
            applied.append(op)
        return applied, rejected


def build_gate(
    mode: str, accepted: Iterable[str], tracker_root: Path, *,
    protected_root: Path | None = None, cache_path: Path | None = None,
) -> OpGate | None:
    """The gate for a tracker (``tracker_root`` is its ``.agent``), or None
    when *mode* is ``off``. The anchors are found as ``htrac verify`` finds
    them; a refused revocation list or protected config becomes the gate's
    ``problem``."""
    from hypergumbo_tracker.protected_config import ProtectedConfigError

    if mode == "off":
        return None
    trust: TrustRoot | None = None
    problem = ""
    try:
        source = find_trust_root(tracker_root / "tracker", protected_root=protected_root)
    except (TrustError, ProtectedConfigError) as e:
        problem = str(e)
    else:
        if source is None:
            problem = "no anchors to verify against (no allowed_signers where the config is read)"
        else:
            trust = source.root
    manifested: frozenset[str] = frozenset()
    manifest_problems: tuple[str, ...] = ()
    if trust is not None:
        manifested, manifest_problems = load_manifests(tracker_root / "tracker", trust)
    return OpGate(
        mode, tuple(accepted), trust, problem, VerifiedCache(cache_path),
        manifested, manifest_problems,
    )


def gate_for(config: Any, tracker_root: Path) -> OpGate | None:
    """``build_gate`` from a ``TrackerConfig``, with the user's verified-ops
    cache for this clone: how ``TrackerSet`` and ``validate_all`` build it."""
    if config.signing_mode == "off":
        return None
    return build_gate(
        config.signing_mode, config.signing_accepted, tracker_root,
        cache_path=verified_cache_path(tracker_root),
    )


# ---------------------------------------------------------------------------
# Manifests: a person vouches for the ops written before signing (decision 9)
# ---------------------------------------------------------------------------


def manifest_payload(actor: str, at: str, digests: Iterable[str]) -> bytes:
    """The bytes of a manifest file, which are the bytes signed: canonical
    JSON naming the person, the time, and the sorted payload digests."""
    return json.dumps(
        {"v": MANIFEST_VERSION, "by": "human", "actor": actor, "at": at,
         "ops": sorted(set(digests))},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode()


def _with_anchors_for(namespace: str, trust: TrustRoot, tmp: Path) -> TrustRoot:
    """*trust* for *namespace*: its anchors as ``cert-authority`` lines in a
    file under *tmp*, and its revocation list (the anchor line in
    ``allowed_signers`` names the op namespace only)."""
    anchors = tmp / ALLOWED_SIGNERS
    anchors.write_text("".join(
        f'* namespaces="{namespace}",cert-authority {key}\n'
        for key in anchor_keys(trust.allowed_signers)
    ))
    return TrustRoot(anchors, krl=trust.krl)


def write_manifest(
    tracker_dir: Path, actor: str, at: str, digests: Iterable[str], key: SigningKey,
) -> Path:
    """Sign and write a manifest under ``<tracker_dir>/manifests/``, the
    signature beside it as ``<name>.sig``; returns the manifest's path."""
    payload = manifest_payload(actor, at, digests)
    body = SshSig().sign(payload, key, NAMESPACE_MANIFEST)
    directory = tracker_dir / MANIFESTS
    directory.mkdir(parents=True, exist_ok=True)
    # The content's digest in the name: two manifests of the same person in
    # the same second are two files, never one replacing the other.
    tag = hashlib.sha256(payload).hexdigest()[:12]
    path = directory / f"{at.replace(':', '')}-{actor}-{tag}.json"
    path.write_bytes(payload)
    path.with_name(path.name + ".sig").write_text(_armor(body))
    return path


def load_manifests(
    tracker_dir: Path, trust: TrustRoot,
) -> tuple[frozenset[str], tuple[str, ...]]:
    """The digests of every manifest under *tracker_dir* whose signature
    verifies for ``person:<actor>`` at its own ``at`` (a manifest signed by
    an agent's key does not count), and why each other one was not used."""
    directory = tracker_dir / MANIFESTS
    digests: set[str] = set()
    problems: list[str] = []
    paths = sorted(directory.glob("*.json")) if directory.is_dir() else []
    if not paths:
        return frozenset(), ()
    with tempfile.TemporaryDirectory(prefix="htrac-manifest-") as tmp:
        anchors = _with_anchors_for(NAMESPACE_MANIFEST, trust, Path(tmp))
        for path in paths:
            sig = path.with_name(path.name + ".sig")
            try:
                payload = path.read_bytes()
                data = json.loads(payload)
                if data.get("v") != MANIFEST_VERSION or not is_person(data.get("by")):
                    problems.append(f"{path.name}: not a manifest of this version by a person")
                    continue
                ok = sig.is_file() and SshSig().verify(
                    payload, _unarmor(sig.read_text()), trust=anchors,
                    principal=f"person:{data['actor']}", namespace=NAMESPACE_MANIFEST,
                    at=verify_time(data["at"]),
                )
            except (OSError, ValueError, KeyError, AttributeError, SigningError) as e:
                problems.append(f"{path.name}: unreadable ({e})")
                continue
            if not ok:
                problems.append(
                    f"{path.name}: its signature does not verify for "
                    f"person:{data['actor']}"
                )
                continue
            digests.update(data.get("ops", []))
    return frozenset(digests), tuple(problems)
