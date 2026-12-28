# SPDX-License-Identifier: AGPL-3.0-or-later
"""The user's lists: followed authors, relays and Git sources in use, adopted assertions.

FOLLOWS (``follows.toml``) holds the keys the reader trusts: ``pull`` installs
what they, and the agents they delegate to, sign. Any other assertion installs
only when the reader adopted it (ADOPTED below) or their policy file admits it
(``policy.py``). A key is checked for shape when it is added; following twice is
a no-op (the label is updated if a new one is given); unfollowing a key that is
not followed is an error, because a typo there would otherwise leave the user
believing they had stopped trusting someone.

RELAYS (``relays.toml``) is where ``publish`` sends and ``pull`` reads. Each
entry is a v3 onion address and, optionally, the URL of the relay's mirror; an
entry without a mirror is publish-only. No relay address ships with the
package: a shipped list would be hard-coded onion addresses, which supply-chain
scanners flag, and would make whoever wrote it a de facto authority in a
network meant to have none. Users add relays by hand.

SOURCES (``sources.toml``) are ordinary Git repositories that ``pull`` reads
and nothing else: a project that keeps signed records in a repository on a
forge, say, contributed by pull request. Each entry is the repository's URL
and, optionally, the user's own label for it. A source holds records at the
same paths as a relay's mirror, and is read exactly like one; it needs no onion
address, because this tool never publishes to a source. Being listed grants no
trust: a source says where to read, FOLLOWS says whom to believe.

ONION ADDRESSES ARE CHECKED IN FULL, not only for length: a v3 address is the
base32 of ``pubkey (32) | checksum (2) | version (1)``, with the checksum being
the first two bytes of ``SHA3-256(".onion checksum" | pubkey | version)``.
Checking it turns a mistyped address into an error at ``relays add`` instead of
a silent publish failure later. Mirror and source URLs must be ``https://``;
``file://`` is accepted too, because it never leaves the machine and is how a
local one is named (the tests and ``scripts/chutney-roundtrip.sh`` use it).
Plain ``http://`` is refused: reads do not go over the onion router, so the only
thing protecting a reader is TLS.

REFUSED (``refused.toml``) is the mirror of FOLLOWS: keys whose work the
reader will not take. A refused key's assertions never install and its
evidence never counts, whatever the follow list, the policy or an earlier
adoption says (``pull.is_refused`` is the one test). It is the reader's own
list and is never published: refusing is a decision about what this machine
installs, not a statement about the key. The command line keeps a key off
both lists at once (refusing a followed key unfollows it; following a refused
key is an error that names ``unrefuse``), and ``pull`` does not rely on that.
Un-refusing a key that is not listed is an error for the reason unfollowing
is: a typo must not leave the reader believing a key is trusted again.

ADOPTED (``adopted.toml``) lists assertions the user installed one by one
with ``social adopt``, whoever signed them (ADR-0069 section 7). Each entry
keeps the assertion's hash, the basis of the adoption and the UTC day. The
basis is what the assertion's match with a repository rested on, or that no
repository was checked; it says when a match was by name only, its versions
not compared. ``pull`` keeps adopted assertions installed.

LOCKED (``locked.toml``) lists, by file name, the installed files the reader
locked with ``social vouch --lock``. A locked file stays when its author
withdraws it; the lock does not hold against the reader's own acts, such as
unfollowing or refusing the author. Nothing is locked unless the reader says
so.

OFFERS (``offers.toml``) holds the answers to questions asked ONCE, and only of
a person at a terminal. There are three. Whether to follow the hypergumbo
project's key (:data:`PROJECT_KEY`), asked by the first ``social pull`` that
finds the follow list empty. Whether to read the project's records repository
(:data:`PROJECT_RECORDS_URL`): put in the same question as the key, or by itself
to a reader who follows the key and does not list the repository; not put at all
while :data:`PROJECT_SOURCE_OFFERED` is False. And whether ``pull`` may run on a
schedule (:data:`OFFER_SCHEDULED_PULL`), asked by the first ``social pull``;
``social schedule on`` and ``off`` change that answer later, and until it is yes
``pull --scheduled`` does nothing. WHY AN OFFER AND NOT A DEFAULT. A key
followed from the start would make whoever ships this package an authority in a
network meant to have none, exactly as a shipped relay list would (RELAYS
above), and a reader would be trusting a key they never saw. An offer is a
question: it names the key, says what following it does, takes no for an answer
when the reader just presses Enter, and is not put again unless the reader asks
for it (``social follow --project``). A yes is one ordinary line in FOLLOWS,
where ``social following`` shows it and ``social unfollow`` removes it. Nothing
is offered about evidence: which keys' evidence admits an assertion stays the
reader's own policy file.

THE PROJECT'S REPOSITORY IS OFFERED TOO, AND GIVES THE PROJECT NO SAY (history:
ADR-0069). A yes lists it in SOURCES, one ordinary line that ``social sources
list`` shows and ``social sources remove`` removes. What a source can do is what
any source can do: serve records, withhold them or serve them late. It cannot
make one install (only the reader's follows, adoptions and policy do that) and
cannot forge one. What it costs the reader is said in the question: the
repository's host sees their IP address and when they pull. No relay address is
offered or shipped.

SCHEDULED-PULL FAILURES (``scheduled-pull.toml``). A pull started by a timer
fails where nobody looks (the journal, cron mail), so it leaves one row here
(the UTC day and the reason), a scheduled pull that fetched everything empties
the file, and the next ``social`` command a person runs at a terminal prints
the row once and empties it (``cli._announce_scheduled_failure``).

FILE FORMAT. The files are small TOML arrays of tables, written whole on each
change (to a temporary file, then renamed:
``hypergumbo_core.safety_zones.user_config_publish``) and read with ``tomllib``.
Strings are written with JSON escaping, which TOML's basic strings accept except
for a raw U+007F: JSON leaves it unescaped and ``tomllib`` refuses the file.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from hypergumbo_core.safety_zones import user_config_mkdir, user_config_publish

from .identity import is_public_key_hex

try:
    import tomllib
except ImportError:  # pragma: no cover - py3.10 fallback
    import tomli as tomllib

__all__ = [
    "OFFER_ANSWERS",
    "OFFER_PROJECT_KEY",
    "OFFER_SCHEDULED_PULL",
    "PROJECT_KEY",
    "PROJECT_LABEL",
    "Adopted",
    "Follow",
    "ListError",
    "Refused",
    "Relay",
    "Source",
    "add_adopted",
    "add_follow",
    "add_locked",
    "add_refused",
    "add_relay",
    "add_source",
    "clear_scheduled_failure",
    "is_onion_v3",
    "read_adopted",
    "read_follows",
    "read_locked",
    "read_offers",
    "read_refused",
    "read_relays",
    "read_scheduled_failure",
    "read_sources",
    "record_offer",
    "record_scheduled_failure",
    "remove_adopted",
    "remove_follow",
    "remove_locked",
    "remove_refused",
    "remove_relay",
    "remove_source",
]


class ListError(ValueError):
    """A list entry is malformed, missing, or the file cannot be read."""


@dataclass(frozen=True)
class Follow:
    key: str
    label: str = ""  # the user's own note about the author


@dataclass(frozen=True)
class Refused:
    key: str
    label: str = ""


@dataclass(frozen=True)
class Adopted:
    hash: str
    basis: str = ""
    day: str = ""


@dataclass(frozen=True)
class Relay:
    address: str
    mirror: str = ""  # "" means publish-only


@dataclass(frozen=True)
class Source:
    url: str
    label: str = ""  # the user's own note about the repository


def _read_table(path: Path, table: str) -> List[Dict[str, str]]:
    if not path.is_file():
        return []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ListError(f"{path} is not valid TOML ({exc})") from exc
    rows = data.get(table, [])
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ListError(f"{path}: [[{table}]] entries expected")
    return rows


def _write_table(path: Path, table: str, rows: List[Dict[str, str]]) -> None:
    user_config_mkdir(path.parent, mode=0o700)
    lines = [f"# Written by `hypergumbo social`. One [[{table}]] per entry.\n"]
    for row in rows:
        lines.append(f"\n[[{table}]]\n")
        lines.extend(f"{k} = {json.dumps(v, ensure_ascii=False)}\n"
                     for k, v in row.items() if v)
    user_config_publish(path, "".join(lines))


# -- offers ----------------------------------------------------------------

#: The hypergumbo project's key: a person key, under whose delegation the
#: project's agents sign. Offered once, never followed unasked (OFFERS above).
PROJECT_KEY = "b3cfcd32055464b40f10232d119e51066b584d3aa6197df32b3796481e356767"  # gitleaks:allow (a public key)
#: The label a yes writes beside it in the follow list.
PROJECT_LABEL = "hypergumbo project"
#: The name the project-key question is remembered under.
OFFER_PROJECT_KEY = "follow-project-key"
#: The project's records repository: signed records only, at the paths a
#: relay's mirror uses. A Git source like any other once listed.
PROJECT_RECORDS_URL = "https://github.com/iterabloom/hypergumbo-records"
#: Whether ``pull`` offers that repository. It stays False until the project
#: has published records there: an offer that leads to an empty repository
#: teaches a reader that pulling does nothing. Turning it on is this one line,
#: changed together with those first records (history: ADR-0069).
PROJECT_SOURCE_OFFERED = False
#: The name the question about that repository is remembered under.
OFFER_PROJECT_SOURCE = "read-project-records"
#: The name the scheduled-pull question is remembered under. A timer that
#: runs ``pull --scheduled`` does nothing until this is answered yes.
OFFER_SCHEDULED_PULL = "scheduled-pull"
#: What an offer can have been answered.
OFFER_ANSWERS = ("yes", "no")


def read_offers(path: Path) -> Dict[str, str]:
    """Each question already put, and its answer. A row with another answer
    than yes or no is not an answer, so its question is put again."""
    return {str(row.get("name")): str(row.get("answer"))
            for row in _read_table(path, "offer") if row.get("answer") in OFFER_ANSWERS}


def record_offer(path: Path, name: str, accepted: bool) -> None:
    """Remember that the question ``name`` was put, and what was answered."""
    answers = {**read_offers(path), name: OFFER_ANSWERS[0 if accepted else 1]}
    _write_table(path, "offer",
                 [{"name": n, "answer": a} for n, a in sorted(answers.items())])


# -- the last scheduled pull's failure ---------------------------------------

def record_scheduled_failure(path: Path, day: str, reason: str) -> None:
    """Leave the one row a failed scheduled pull leaves: the day and why."""
    _write_table(path, "failure", [{"day": day, "reason": reason}])


def clear_scheduled_failure(path: Path) -> None:
    """Empty the file, when it holds a row (a scheduled pull that worked)."""
    if read_scheduled_failure(path) is not None:
        _write_table(path, "failure", [])


def read_scheduled_failure(path: Path) -> Optional[Tuple[str, str]]:
    """``(day, reason)`` of the row, or None. A file that does not read is no
    row: this note must never stand between a person and their command."""
    try:
        rows = _read_table(path, "failure")
    except ListError:
        return None
    for row in rows:
        if row.get("day") and row.get("reason"):
            return str(row["day"]), str(row["reason"])
    return None


# -- follows ---------------------------------------------------------------

def read_follows(path: Path) -> List[Follow]:
    """The follow list, in the order keys were added."""
    out = []
    for row in _read_table(path, "follow"):
        key = row.get("key")
        if not is_public_key_hex(key):
            raise ListError(f"{path}: malformed key {key!r}")
        out.append(Follow(str(key), str(row.get("label", ""))))
    return out


def add_follow(path: Path, key: str, label: str = "") -> bool:
    """Follow ``key``; True if it was new, False if already followed."""
    key = key.strip().lower()
    if not is_public_key_hex(key):
        raise ListError(f"{key!r} is not a public key (64 hex characters)")
    follows = read_follows(path)
    existing = next((f for f in follows if f.key == key), None)
    if existing and (not label or label == existing.label):
        return False
    if existing is None:
        follows.append(Follow(key, label))
    else:
        follows = [Follow(key, label) if f.key == key else f for f in follows]
    _write_table(path, "follow", [{"key": f.key, "label": f.label} for f in follows])
    return existing is None


def remove_follow(path: Path, key: str) -> None:
    """Stop following ``key``; :class:`ListError` if it was not followed."""
    key = key.strip().lower()
    follows = read_follows(path)
    if not any(f.key == key for f in follows):
        raise ListError(f"not following {key!r}")
    _write_table(path, "follow",
                 [{"key": f.key, "label": f.label} for f in follows if f.key != key])


# -- refused keys -----------------------------------------------------------

def read_refused(path: Path) -> List[Refused]:
    """The refused-keys list, in the order keys were added."""
    out = []
    for row in _read_table(path, "refused"):
        key = row.get("key")
        if not is_public_key_hex(key):
            raise ListError(f"{path}: malformed key {key!r}")
        out.append(Refused(str(key), str(row.get("label", ""))))
    return out


def _write_refused(path: Path, refused: List[Refused]) -> None:
    _write_table(path, "refused", [{"key": r.key, "label": r.label} for r in refused])


def add_refused(path: Path, key: str, label: str = "") -> bool:
    """Refuse ``key``; True if it was new or its label changed, False otherwise."""
    key = key.strip().lower()
    if not is_public_key_hex(key):
        raise ListError(f"{key!r} is not a public key (64 hex characters)")
    refused = read_refused(path)
    existing = next((r for r in refused if r.key == key), None)
    if existing and (not label or label == existing.label):
        return False
    _write_refused(path, [r for r in refused if r.key != key] + [Refused(key, label)])
    return True


def remove_refused(path: Path, key: str) -> None:
    """Stop refusing ``key``; :class:`ListError` if it was not refused."""
    key = key.strip().lower()
    refused = read_refused(path)
    if not any(r.key == key for r in refused):
        raise ListError(f"{key!r} is not on your refused list")
    _write_refused(path, [r for r in refused if r.key != key])


# -- adopted ---------------------------------------------------------------

def read_adopted(path: Path) -> List[Adopted]:
    """The adopted assertions, in the order they were adopted."""
    out = []
    for row in _read_table(path, "adopted"):
        sha = row.get("hash")
        if not isinstance(sha, str) or len(sha) != 64 or not _is_hex(sha):
            raise ListError(f"{path}: malformed assertion hash {sha!r}")
        out.append(Adopted(sha, str(row.get("basis", "")), str(row.get("day", ""))))
    return out


def _is_hex(text: str) -> bool:
    return all(c in "0123456789abcdef" for c in text)


def add_adopted(path: Path, entry: Adopted) -> bool:
    """Adopt an assertion; True if it was new."""
    adopted = read_adopted(path)
    if any(a.hash == entry.hash for a in adopted):
        return False
    adopted.append(entry)
    _write_table(path, "adopted",
                 [{"hash": a.hash, "basis": a.basis, "day": a.day} for a in adopted])
    return True


def remove_adopted(path: Path, sha: str) -> None:
    """Stop adopting ``sha``; :class:`ListError` if it was not adopted."""
    adopted = read_adopted(path)
    if not any(a.hash == sha for a in adopted):
        raise ListError(f"{sha} is not adopted")
    _write_table(path, "adopted", [{"hash": a.hash, "basis": a.basis, "day": a.day}
                                   for a in adopted if a.hash != sha])


# -- locked ----------------------------------------------------------------

#: The name of a file ``pull`` installed (``pull.installed_name``).
_INSTALLED_NAME = re.compile(r"\A00-social--[0-9a-f]{8}--[0-9a-f]{8}\.yaml\Z")


def read_locked(path: Path) -> List[str]:
    """The installed files the reader locked, by file name, in the order they
    were locked. A locked file stays when its author withdraws it; nothing
    else about it changes, and nothing is locked unless the reader says so."""
    names = []
    for row in _read_table(path, "locked"):
        name = row.get("file")
        if not isinstance(name, str) or not _INSTALLED_NAME.match(name):
            raise ListError(f"{path}: {name!r} is not the name of an installed file")
        names.append(name)
    return names


def add_locked(path: Path, name: str) -> bool:
    """Lock the installed file ``name``; True if it was not locked before."""
    if not _INSTALLED_NAME.match(name):
        raise ListError(f"{name!r} is not the name of an installed file")
    names = read_locked(path)
    if name in names:
        return False
    _write_table(path, "locked", [{"file": n} for n in [*names, name]])
    return True


def remove_locked(path: Path, name: str) -> bool:
    """Unlock ``name``; True if it was locked."""
    names = read_locked(path)
    if name not in names:
        return False
    _write_table(path, "locked", [{"file": n} for n in names if n != name])
    return True


# -- relays ----------------------------------------------------------------

_ONION_SUFFIX = ".onion"


def _onion_checksum(pubkey: bytes, version: bytes) -> bytes:
    return hashlib.sha3_256(b".onion checksum" + pubkey + version).digest()[:2]


def is_onion_v3(address: str) -> bool:
    """True for a well-formed v3 onion address with a correct checksum."""
    if not address.endswith(_ONION_SUFFIX):
        return False
    label = address[: -len(_ONION_SUFFIX)]
    if len(label) != 56 or label != label.lower():
        return False
    try:
        raw = base64.b32decode(label.upper())
    except ValueError:
        return False
    pubkey, checksum, version = raw[:32], raw[32:34], raw[34:]
    return version == b"\x03" and checksum == _onion_checksum(pubkey, version)


def _check_url(url: str, what: str = "mirror") -> None:
    if not (url.startswith("https://") or url.startswith("file://")):
        raise ListError(f"{what} {url!r} must be an https:// (or local file://) URL")


def read_relays(path: Path) -> List[Relay]:
    """The relay list, in the order relays were added."""
    out = []
    for row in _read_table(path, "relay"):
        address = str(row.get("address", ""))
        if not is_onion_v3(address):
            raise ListError(f"{path}: malformed onion address {address!r}")
        mirror = str(row.get("mirror", ""))
        if mirror:
            _check_url(mirror)
        out.append(Relay(address, mirror))
    return out


def add_relay(path: Path, address: str, mirror: Optional[str] = None) -> bool:
    """Add a relay; True if new, False if the same entry was already listed.

    Re-adding a listed address with a different mirror replaces the mirror.
    """
    address = address.strip().lower()
    if not is_onion_v3(address):
        raise ListError(
            f"{address!r} is not a v3 onion address (56 base32 characters + .onion, "
            f"with a valid checksum)")
    mirror = (mirror or "").strip()
    if mirror:
        _check_url(mirror)
    relays = read_relays(path)
    existing = next((r for r in relays if r.address == address), None)
    if existing == Relay(address, mirror):
        return False
    if existing is None:
        relays.append(Relay(address, mirror))
    else:
        relays = [Relay(address, mirror) if r.address == address else r for r in relays]
    _write_table(path, "relay", [{"address": r.address, "mirror": r.mirror} for r in relays])
    return existing is None


def remove_relay(path: Path, address: str) -> None:
    """Remove a relay; :class:`ListError` if it was not listed."""
    address = address.strip().lower()
    relays = read_relays(path)
    if not any(r.address == address for r in relays):
        raise ListError(f"relay {address!r} is not in the relay list")
    _write_table(path, "relay", [{"address": r.address, "mirror": r.mirror}
                                 for r in relays if r.address != address])


# -- sources ---------------------------------------------------------------

def read_sources(path: Path) -> List[Source]:
    """The Git sources, in the order they were added."""
    out = []
    for row in _read_table(path, "source"):
        url = str(row.get("url", ""))
        _check_url(url, "source")
        out.append(Source(url, str(row.get("label", ""))))
    return out


def add_source(path: Path, url: str, label: str = "") -> bool:
    """List a Git source; True if it was new, False if already listed.

    Re-adding a listed URL with a new label replaces the label.
    """
    url = url.strip()
    _check_url(url, "source")
    sources = read_sources(path)
    existing = next((s for s in sources if s.url == url), None)
    if existing and (not label or label == existing.label):
        return False
    if existing is None:
        sources.append(Source(url, label))
    else:
        sources = [Source(url, label) if s.url == url else s for s in sources]
    _write_table(path, "source", [{"url": s.url, "label": s.label} for s in sources])
    return existing is None


def remove_source(path: Path, url: str) -> None:
    """Remove a Git source; :class:`ListError` if it was not listed."""
    url = url.strip()
    sources = read_sources(path)
    if not any(s.url == url for s in sources):
        raise ListError(f"source {url!r} is not in the source list")
    _write_table(path, "source",
                 [{"url": s.url, "label": s.label} for s in sources if s.url != url])
