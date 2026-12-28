# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who answers for a record: person keys, agent keys and delegations.

THE ROLES ARE THE TRACKER'S (ADR-0067, owner's definitions). A **person** is a
system where responsibility for an act comes to rest: answerable, accountable,
the one who can get in trouble if things go wrong. An **agent** is a system
acting on behalf of a person or of another agent. Both name a relationship, not
a kind of being: a human acting for someone else is an agent here, and a key
whose holder takes responsibility for what it signs is a person key whatever
runs it.

EVERY RECORD SAYS WHICH ROLE SIGNED IT (``role``) and, for an agent, carries
the chain of **delegations** that ends at a person (``delegation``), so a reader
can always say who answers for it without fetching anything. A delegation is a
small statement signed by the principal::

    v                   1
    kind                "delegation"
    agent               the agent's public key
    principal           the signer's public key
    principal_role      "person", or "agent" for a sub-delegation
    created_day         "YYYY-MM-DD"
    expires_day         "YYYY-MM-DD"; at most :data:`MAX_DAYS` after created_day
    attestation_sha256  the statement the principal accepts for what the agent
                        signs (``attestation.py``)
    sig_alg             "ed25519"
    sig                 the principal's signature over the other fields

A record's chain lists the statement naming its own author first, then the one
naming that statement's principal, and so on; it is valid when every link
verifies, each statement's principal is the next one's agent, only the last
names a person principal, the chain has at most :data:`MAX_CHAIN` links and no
key appears twice, and the record's own ``created_day`` falls inside every
statement's days. The person at the end is whom the record is for
(:func:`answerable`), the ``for`` of ADR-0067.

A PERSON KEY CLAIMS ITS ROLE BY SIGNING. Nothing in a decentralised network
can certify who holds a key, and ADR-0066's root-issued certificates have no
counterpart here. Signing as a person is taking responsibility; that claim is
the point, not a credential. What the model adds is that an agent's records
always say whom they are for, and that the person, by signing the delegation,
accepted the publisher statement for them.

A BROKEN CHAIN MAKES THE RECORD INVALID. An agent record whose chain is
missing, malformed, expired at the record's day, or signed by the wrong key
fails ``verify_envelope`` like a bad signature: relays refuse it and ``pull``
rejects it, naming the reason. There is no half-trusted state.

DATES ARE THE SIGNERS' OWN. ``created_day`` is self-reported, so expiry bounds
what an honest agent signs, not what a thief with the agent's key can backdate.
Expiry is a limit on careless reuse. Nothing withdraws a delegation early: a
retraction withdraws assertions and evidence records, and only those its own key
signed (ADR-0069 answer 3), so a person cannot retract what an agent signed for
them, nor the delegation. A reader who trusts neither refuses the agent's key.

THE SIGNATURE ALGORITHM IS NAMED (``sig_alg``) on every record and every
delegation. Version 1 accepts only ``ed25519``; a later version can add or
switch algorithms without guessing how an old record was signed (ADR-0069,
"If elliptic curves break").
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from . import attestation
from .identity import Identity, is_public_key_hex, verify_signature

__all__ = [
    "DEFAULT_DAYS",
    "MAX_CHAIN",
    "MAX_DAYS",
    "ROLES",
    "SIG_ALGS",
    "DelegationError",
    "Signer",
    "answerable",
    "check_chain",
    "delegate",
    "load_signer",
]

ROLES = ("person", "agent")
SIG_ALGS = ("ed25519",)
MAX_CHAIN = 4
DEFAULT_DAYS = 365
MAX_DAYS = 3 * 365
STATEMENT_FIELDS = frozenset({
    "v", "kind", "agent", "principal", "principal_role", "created_day",
    "expires_day", "attestation_sha256", "sig_alg", "sig",
})
_DAY_RE = re.compile(r"\A\d{4}-\d{2}-\d{2}\Z")


class DelegationError(ValueError):
    """A delegation or a chain of them is malformed or does not verify."""


def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _day(text: Any, name: str) -> date:
    if not isinstance(text, str) or not _DAY_RE.match(text):
        raise DelegationError(f"malformed {name}")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise DelegationError(f"malformed {name}") from None


def delegate(
    principal: Identity, principal_role: str, agent_key: str, *,
    days: int = DEFAULT_DAYS, created_day: Optional[str] = None,
) -> Dict[str, Any]:
    """A signed statement that ``agent_key`` acts for ``principal``."""
    if principal_role not in ROLES:
        raise DelegationError(f"principal_role must be one of {', '.join(ROLES)}")
    if not is_public_key_hex(agent_key) or agent_key == principal.public_key_hex:
        raise DelegationError("the agent must be another 64-hex public key")
    if not 1 <= days <= MAX_DAYS:
        raise DelegationError(f"a delegation lasts 1 to {MAX_DAYS} days")
    start = date.fromisoformat(created_day) if created_day else datetime.now(
        timezone.utc).date()
    statement: Dict[str, Any] = {
        "v": 1, "kind": "delegation", "agent": agent_key,
        "principal": principal.public_key_hex, "principal_role": principal_role,
        "created_day": start.isoformat(),
        "expires_day": (start + timedelta(days=days)).isoformat(),
        "attestation_sha256": attestation.CURRENT, "sig_alg": "ed25519",
    }
    statement["sig"] = principal.sign(_canonical(statement))
    return statement


def _check_statement(statement: Any) -> None:
    if not isinstance(statement, dict) or set(statement) != STATEMENT_FIELDS:
        raise DelegationError("a delegation has the wrong fields")
    if statement["v"] != 1 or isinstance(statement["v"], bool) \
            or statement["kind"] != "delegation":
        raise DelegationError("unsupported delegation version or kind")
    if statement["sig_alg"] not in SIG_ALGS:
        raise DelegationError("unsupported signature algorithm")
    if statement["principal_role"] not in ROLES:
        raise DelegationError("principal_role must be person or agent")
    for name in ("agent", "principal"):
        if not is_public_key_hex(statement[name]):
            raise DelegationError(f"delegation {name} is not a public key")
    start = _day(statement["created_day"], "created_day")
    end = _day(statement["expires_day"], "expires_day")
    if not start < end <= start + timedelta(days=MAX_DAYS):
        raise DelegationError(f"a delegation lasts 1 to {MAX_DAYS} days")
    if statement["attestation_sha256"] not in attestation.ACCEPTED:
        raise DelegationError("delegation names no attestation this client accepts")
    sig = statement["sig"]
    unsigned = {k: v for k, v in statement.items() if k != "sig"}
    if not isinstance(sig, str) or not verify_signature(
            statement["principal"], _canonical(unsigned), sig):
        raise DelegationError("delegation signature does not verify")


def check_chain(author: str, chain: Any, record_day: str) -> str:
    """The person key an agent's record is for; DelegationError if the chain
    from ``author`` does not reach a person on ``record_day``."""
    if not isinstance(chain, list) or not 1 <= len(chain) <= MAX_CHAIN:
        raise DelegationError(
            f"an agent's record carries 1 to {MAX_CHAIN} delegations ending at a person")
    day = _day(record_day, "created_day")
    expected, seen = author, {author}
    for i, statement in enumerate(chain):
        _check_statement(statement)
        if statement["agent"] != expected:
            raise DelegationError("the delegations do not link the author to a person")
        last = i == len(chain) - 1
        if (statement["principal_role"] == "person") != last:
            raise DelegationError("only the last delegation may name a person principal")
        if not date.fromisoformat(statement["created_day"]) <= day \
                < date.fromisoformat(statement["expires_day"]):
            raise DelegationError("a delegation was not in force on the record's day")
        expected = statement["principal"]
        if expected in seen:
            raise DelegationError("a key appears twice in the delegations")
        seen.add(expected)
    return str(expected)


def answerable(record: Mapping[str, Any]) -> str:
    """The person key that answers for a verified record."""
    if record["role"] == "person":
        return str(record["author"])
    return str(record["delegation"][-1]["principal"])


def signed_by(record: Mapping[str, Any]) -> str:
    """``author8``, or ``agent8 for person8``."""
    author = str(record["author"])[:8]
    if record["role"] == "person":
        return author
    return f"{author} for {answerable(record)[:8]}"


# -- the local signer --------------------------------------------------------

class Signer:
    """The user's key, the role it signs in, and an agent's delegation chain."""

    def __init__(self, identity: Identity, role: str = "person",
                 chain: Sequence[Mapping[str, Any]] = ()) -> None:
        self.identity = identity
        self.role = role
        self.chain = [dict(s) for s in chain]

    def require_chain(self) -> None:
        if self.role == "agent" and not self.chain:
            raise DelegationError(
                "this key is an agent key with no delegation; ask the person it acts "
                f"for to run `hypergumbo social delegate {self.identity.public_key_hex}`, "
                "then `hypergumbo social accept-delegation FILE`")


def read_role(path: Path) -> str:
    """The role in ``path``; "person" when absent (keys made before roles)."""
    if not path.is_file():
        return "person"
    role = path.read_text(encoding="utf-8").strip()
    if role not in ROLES:
        raise DelegationError(f"{path} must say person or agent, not {role!r}")
    return role


def read_chain(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        chain = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise DelegationError(f"{path} is not JSON ({exc})") from exc
    if not isinstance(chain, list):
        raise DelegationError(f"{path} must hold a list of delegations")
    return chain


def load_signer(identity: Identity, role_path: Path, chain_path: Path) -> Signer:
    return Signer(identity, read_role(role_path), read_chain(chain_path))
