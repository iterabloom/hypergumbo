# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pulling: read envelopes from mirrors and Git sources, keep followed
authors, install them.

THE INSTALL RULE (the security property this package exists to keep). Every
file :func:`install` writes comes from
:func:`~hypergumbo_social.families.community_text`. That refuses, whole, a
payload holding a key or a value outside the field allowlist (``fields.py``),
with an error that repeats none of it, and stamps the rest, so it declares
``provenance: community`` whatever the publisher wrote. A payload claiming
``builtin`` and a payload with no provenance line are both REWRITTEN to
community rather than refused: refusing would throw away a useful overlay
because of one line the reader is about to overwrite anyway, and rewriting
leaves no path by which a network peer vouches on the reader's behalf. The
stamped text is then checked, with the family's loader too, so what lands on
disk is exactly what the loader will accept.

WHERE FILES LAND. Straight into the reader's own
``$XDG_CONFIG_HOME/hypergumbo/<family>.d/`` directory, named
``00-social--<author8>--<assertion8>.yaml``. The loaders list a channel with
``sorted(glob("*.yaml"))``, lowest precedence first, so ``00-`` sorts pulled
files before the user's own and the user's rows win a clash. The next run sees
them without a cleared cache: a channel the analysis reads is part of the
results-cache key (core's ``analysis_channel_token``), and the other channels
are read on every run.

WHAT IS READ. :func:`collect` walks ``feeds/<author>/<hash>.json`` under a
mirror directory and :func:`collect_evidence` walks
``evidence/<subject>/<hash>.json``. A file whose record does not verify, or does
not sit at the path its own content names, is rejected and counted; symlinks
and oversized files are skipped unread. A rejected file is named only when its
name has the form of a record's place, two hashes; any other name is text the
mirror's owner chose, and a fixed phrase stands for it. A Git source is a mirror
directory here like any other: its records pass the same checks.
:func:`collect_retractions` walks ``retractions/<author>/<hash>.json`` the same
way. Assertions from several mirrors merge by ``(author, assertion hash)``,
evidence and retractions by their own hash, so a record that reached several
relays counts once (:func:`merge`).

EVIDENCE IS SHOWN, NOT WEIGHED (ADR-0069 sections 3 and 4). Followed authors'
assertions install whatever evidence says; evidence admits an assertion only
through a rule of the reader's own policy (BEYOND FOLLOWS below). For each
installed assertion the command line lists its evidence records one per line, by
their observations (``evidence.describe``); nothing is counted, summed or
ranked. Every valid record read, followed or not, is also kept in a local store
(:func:`keep`) under the cache, so ``suggest`` can work offline.

BEYOND FOLLOWS (ADR-0069 sections 5 and 7). ``install`` also takes ``extra``:
assertions the reader's policy admits on evidence (``policy.py``) or that the
reader adopted one by one (``social adopt``), whoever signed them. The command
line decides over the local store, not only what this pull read, so an
assertion stays installed while its reason holds even when a mirror stops
carrying it.

FOLLOWING A PERSON TRUSTS THEIR AGENTS (ADR-0067). An assertion signed by an
agent key installs when the reader follows the agent key or the person its
delegation chain ends at (:func:`is_followed`).

REFUSED KEYS COME FIRST (``lists.py``, REFUSED). :func:`is_refused` is asked
before anything else about a record: a refused key's assertion is not
installed though the reader follows the key, though the policy admits it and
though the reader adopted it, and a file it had installed is removed. The
same rows signed by a key that is not refused install as that key's. A key
is refused when it signed the record, when it is the person the record
answers to, or when it stands anywhere in the record's delegation chain, so
refusing a person refuses what their agents sign.

RETRACTIONS (ADR-0069 answer 3). A retraction withdraws the assertions and the
evidence records it names that ITS OWN KEY signed (:func:`withdrawn_by`), and
nothing else: not another key's copy of the same rows, not what an agent signed
for the retraction's signer, not another retraction. One that names a record
only other keys signed is reported and has no effect on it
(:func:`reject_foreign`). A withdrawn assertion does not install, whatever
follow, adoption or policy says, and its installed file is removed; a withdrawn
evidence record is neither counted nor shown (:func:`standing`). It is FINAL: no
date is compared, a retraction may arrive before its target, and it is kept in
the local store, so the target stays withdrawn when it is signed again or read
from a mirror that lacks the retraction. The store is a cache: after it is
deleted, a retraction holds again once some mirror supplies it. WITHDRAWAL WINS:
the file goes from every reader, one who vouched for it included, and the pull
says that they had. An author who withdraws work is saying it should not be
relied on, and a reader who trusted it is the reader that most needs to hear
that. The one exception is a file the reader LOCKED (``lists.read_locked``;
never a default): it stays, and every pull says again that its author withdrew
it. Rows the reader picked out of a file into a second file
(:data:`ROWS_SUFFIX`) follow their original in all of this. Refusal is asked
first, so while a key is refused its retractions change nothing, not even a
count. The report holds hashes and fixed phrases, never the reason.

UNFOLLOW. A pull removes installed files whose author is no longer followed
(matched by the ``00-social--<author8>--`` prefix) and that no follow, adoption
or policy admitted in this run either, so a policy change takes effect at the
next pull. ``social unfollow``, ``refuse`` and ``unadopt`` do not wait for one:
the command line removes what they stop admitting at once. Files of followed
authors are kept even when a mirror no longer carries them: a mirror going quiet
is not a retraction. Unfollowing and refusing remove a file whether or not the
reader vouched for it or locked it: a lock answers an author's withdrawal, and
these are the reader's own acts. The pull says when a locked file went this way.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    AbstractSet,
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Set,
    Tuple,
    TypeVar,
)

import yaml
from hypergumbo_core.safety_zones import (
    user_config_mkdir,
    user_config_unlink,
    user_config_write,
)

from .envelope import (
    KIND,
    KIND_EVIDENCE,
    KIND_RETRACTION,
    MAX_RETRACTION_BYTES,
    Envelope,
    EnvelopeError,
    assertion_sha256,
    mirror_path,
    parse,
    record_id,
)
from .families import OverlayError, accepted_families, community_text, shown_family
from .publish import MAX_ENVELOPE_BYTES, MAX_EVIDENCE_BYTES, write_to_store
from .roles import answerable, signed_by

__all__ = [
    "PREFIX",
    "PullReport",
    "channel",
    "collect",
    "collect_evidence",
    "collect_retractions",
    "evidence_by_subject",
    "find_assertion",
    "install",
    "installed_name",
    "is_followed",
    "is_refused",
    "keep",
    "merge",
    "on_record",
    "reject_foreign",
    "standing",
    "withdrawn_by",
]

PREFIX = "00-social--"
#: A record's place in a mirror, both parts hashes or keys.
_PLACE_RE = re.compile(r"\A[a-z]+/[0-9a-f]{64}/[0-9a-f]{64}\.json\Z")
_REF_RE = re.compile(r"\A[0-9a-f]{8,64}\Z")

Key = Tuple[str, str]
K = TypeVar("K")


@dataclass
class PullReport:
    installed: List[Path] = field(default_factory=list)
    unchanged: int = 0
    not_followed: int = 0
    rejected: List[str] = field(default_factory=list)
    removed: List[Path] = field(default_factory=list)
    #: the members of ``removed`` that went because a refused key signed them
    removed_refused: List[Path] = field(default_factory=list)
    #: assertions not installed because a refused key signed them
    refused: int = 0
    #: labels of assertions not installed only because their author withdrew them
    withdrawn: List[str] = field(default_factory=list)
    #: the members of ``removed`` that went because their author withdrew them
    removed_withdrawn: List[Path] = field(default_factory=list)
    #: the members of ``removed_withdrawn`` the reader had vouched for
    removed_vouched: List[Path] = field(default_factory=list)
    #: withdrawn files left in place because the reader locked them
    kept_locked: List[Path] = field(default_factory=list)
    #: the members of ``removed`` the reader had locked, gone for another
    #: reason than their author's withdrawal
    removed_locked: List[Path] = field(default_factory=list)
    #: the file names follow, adoption or policy admitted in this run
    admitted: Set[str] = field(default_factory=set)
    #: (label, assertion hash) of every assertion now installed
    present: List[Tuple[str, str]] = field(default_factory=list)
    #: assertion hash -> why it is installed, for those no followed key signed
    because: Dict[str, str] = field(default_factory=dict)


#: What the name of a file of rows picked out of an installed file ends in,
#: before ``.yaml``. Such a file stands and falls with its original.
ROWS_SUFFIX = "--rows"


def original_name(name: str) -> str:
    """The installed file a file named ``name`` belongs to: itself, or for a
    file of picked rows the file they were picked from."""
    stem, dot, ext = name.rpartition(".")
    return f"{stem[:-len(ROWS_SUFFIX)]}{dot}{ext}" if stem.endswith(ROWS_SUFFIX) else name


def installed_name(envelope: Envelope) -> str:
    """``00-social--<author8>--<assertion8>.yaml``."""
    return f"{PREFIX}{envelope['author'][:8]}--{assertion_sha256(envelope)[:8]}.yaml"


def _read(root: Path, where: str, kind: str, limit: int,
          report: PullReport) -> List[Envelope]:
    found: List[Envelope] = []
    top = root / where
    if not top.is_dir():
        return found
    for path in sorted(top.glob("*/*.json")):
        rel = path.relative_to(root).as_posix()
        shown = rel if _PLACE_RE.match(rel) else "a file whose name is not a hash"
        if path.is_symlink() or not path.is_file():
            report.rejected.append(f"{shown}: not a regular file")
            continue
        if path.stat().st_size > limit:
            report.rejected.append(f"{shown}: larger than {limit} bytes")
            continue
        try:
            envelope = parse(path.read_bytes())
        except EnvelopeError as exc:
            report.rejected.append(f"{shown}: {exc}")
            continue
        if envelope["kind"] != kind or mirror_path(envelope) != rel:
            report.rejected.append(f"{shown}: stored at the wrong path for its content")
            continue
        found.append(envelope)
    return found


def collect(root: Path, report: PullReport) -> Dict[Key, Envelope]:
    """Every valid assertion under ``root/feeds``, keyed by (author, hash)."""
    return {(e["author"], assertion_sha256(e)): e
            for e in _read(root, "feeds", KIND, MAX_ENVELOPE_BYTES, report)}


def collect_evidence(root: Path, report: PullReport) -> Dict[str, Envelope]:
    """Every valid evidence record under ``root/evidence``, keyed by its hash."""
    return {record_id(e): e
            for e in _read(root, "evidence", KIND_EVIDENCE, MAX_EVIDENCE_BYTES, report)}


def collect_retractions(root: Path, report: PullReport) -> Dict[str, Envelope]:
    """Every valid retraction under ``root/retractions``, keyed by its hash."""
    return {record_id(e): e for e in _read(
        root, "retractions", KIND_RETRACTION, MAX_RETRACTION_BYTES, report)}


def withdrawn_by(retractions: Mapping[str, Envelope]) -> Set[Key]:
    """What the retractions withdraw, as (key, record hash): each names records
    of its own signing key and can reach no other's."""
    return {(r["author"], sha) for r in retractions.values() for sha in r["withdrawn"]}


def standing(records: Mapping[K, Envelope], withdrawn: AbstractSet[Key],
             refused: AbstractSet[str] = frozenset()) -> Dict[K, Envelope]:
    """``records`` without the withdrawn ones. One a refused key signed stays
    in, for the caller to treat as refused: refusal comes first."""
    return {k: e for k, e in records.items()
            if (e["author"], record_id(e)) not in withdrawn or is_refused(e, refused)}


def reject_foreign(retractions: Mapping[str, Envelope], records: Iterable[Envelope],
                   report: PullReport, refused: AbstractSet[str] = frozenset()) -> None:
    """Report each retraction that names one of ``records`` which only other
    keys signed. A refused key's are passed over: the reader wants none of it."""
    signers: Dict[str, Set[str]] = {}
    for record in records:
        signers.setdefault(record_id(record), set()).add(record["author"])
    for _hash, retraction in sorted(retractions.items()):
        author = retraction["author"]
        if not is_refused(retraction, refused) and any(
                author not in signers.get(sha, {author}) for sha in retraction["withdrawn"]):
            report.rejected.append(
                f"{mirror_path(retraction)}: names a record another key signed, "
                "which only that key can withdraw; ignored")


def find_assertion(store: Path, ref: str, refused: AbstractSet[str] = frozenset(),
                   withdrawn: AbstractSet[Key] = frozenset()) -> Envelope:
    """The stored assertion whose hash starts with ``ref`` (8 to 64 hex digits).

    Raises ValueError when ``ref`` is malformed, names nothing, or names
    several assertions. The same assertion signed by two authors is the same
    rows for the same domain, so either copy serves, except that a copy no key
    in ``refused`` signed and its author did not withdraw is returned when there
    is one.
    """
    if not _REF_RE.match(ref):
        raise ValueError(f"{ref!r} is not an assertion hash (give at least 8 hex digits)")
    found: Dict[str, Envelope] = {}
    passed_over: Set[str] = set()  # found only as a refused or withdrawn copy
    for (author, sha), envelope in sorted(collect(store, PullReport()).items()):
        if not sha.startswith(ref) or (sha in found and sha not in passed_over):
            continue
        if is_refused(envelope, refused) or (author, sha) in withdrawn:
            passed_over.add(sha)
            found.setdefault(sha, envelope)
        else:
            passed_over.discard(sha)
            found[sha] = envelope
    if not found:
        raise ValueError(f"no assertion {ref} in the local store; pull or publish it first")
    if len(found) > 1:
        raise ValueError(f"{ref} names {len(found)} assertions; give more of the hash")
    return next(iter(found.values()))


def evidence_by_subject(evidence: Mapping[str, Envelope]) -> Dict[str, List[Envelope]]:
    """Evidence records grouped by the assertion they are about, each group in
    hash order (a fixed order that says nothing about the records)."""
    grouped: Dict[str, List[Envelope]] = {}
    for _hash, record in sorted(evidence.items()):
        grouped.setdefault(record["subject"], []).append(record)
    return grouped


def on_record(
    person: str, assertions: Mapping[Key, Envelope], evidence: Mapping[str, Envelope],
    withdrawn: AbstractSet[Key], counts: Callable[[Envelope], bool],
    apart_from: AbstractSet[str] = frozenset(),
) -> List[str]:
    """What this reader's store holds against the assertions ``person``
    answers for (its own and its agents'), one line an act: the assertion was
    withdrawn by its signer, or a record ``counts`` accepts (one of the
    reader's evidence keys) contradicted it. ``apart_from`` are assertion
    hashes shown elsewhere already.

    THE ACTS, NEVER A NUMBER (ADR-0069 section 4). The lines are listed,
    in hash order, and nothing counts, sums or ranks them: a figure per key
    would be a rating, and one that keys, which cost nothing to make, could
    shed by starting over. What a key did stays readable as what it did."""
    from .policy import contradicts

    grouped = evidence_by_subject(evidence)
    lines: List[str] = []
    for (author, sha), envelope in sorted(assertions.items()):
        if answerable(envelope) != person or sha in apart_from:
            continue
        label = f"{signed_by(envelope)}/{sha[:8]} ({shown_family(envelope['family'])})"
        if (author, sha) in withdrawn:
            lines.append(f"{label}: withdrawn by its author")
        lines.extend(
            f"{label}: contradicted by evidence {record_id(record)[:8]} by {signed_by(record)}"
            for record in grouped.get(sha, []) if counts(record) and contradicts(record))
    return lines


def keep(store: Path, *sources: Mapping[Any, Envelope]) -> int:
    """Copy records into the local store at their mirror paths; the count new."""
    return sum(write_to_store(e, store)[1] for source in sources for e in source.values())


def merge(sources: Iterable[Mapping[K, Envelope]]) -> Dict[K, Envelope]:
    """Union of several mirrors' records; the same record collapses to one."""
    merged: Dict[K, Envelope] = {}
    for source in sources:
        for key, envelope in source.items():
            merged.setdefault(key, envelope)
    return merged


def channel(family: str) -> Optional[str]:
    from hypergumbo_core.yaml_catalogs import YAML_CATALOGS

    return next((s.user_channel for s in YAML_CATALOGS if s.directory == family), None)


def install(
    envelopes: Mapping[Key, Envelope], followed: Set[str], home: Path,
    report: PullReport, extra: Optional[Mapping[str, str]] = None,
    remove: bool = True, refused: AbstractSet[str] = frozenset(),
    withdrawn: AbstractSet[Key] = frozenset(), write: bool = True,
    locked: AbstractSet[str] = frozenset(),
) -> PullReport:
    """Install, as community files in ``home``'s channels, the assertions of
    followed authors and those whose hash is in ``extra`` (hash -> why: the
    policy admitted it, or the user adopted it). An ``extra`` assertion signed
    by several unfollowed keys is the same rows for the same domain, so it is
    installed once. Nothing a key in ``refused`` signed is installed, and what
    such a key had installed is removed, whatever the other arguments say. The
    same goes for an assertion in ``withdrawn`` (:func:`withdrawn_by`), vouched
    for or not, except a file whose name is in ``locked``."""
    extra = extra or {}
    families = set(accepted_families())
    placed: Set[str] = set()
    admitted: Set[str] = set()
    banned: Set[str] = set()
    gone: Set[Path] = set()
    for (author, sha), envelope in sorted(envelopes.items()):
        if is_refused(envelope, refused):
            report.refused += 1
            banned.add(installed_name(envelope))
            continue
        target = home / str(channel(envelope["family"])) / installed_name(envelope)
        trusted = is_followed(envelope, followed)
        if not trusted and (sha not in extra or sha in placed):
            report.not_followed += 1
            continue
        family = envelope["family"]
        label = f"{signed_by(envelope)}/{sha[:8]} ({shown_family(family)})"
        if (author, sha) in withdrawn:
            # Only here, after follow, adoption or policy admitted it: the
            # retraction is then the one reason its file goes or, locked,
            # stays. A withdrawn record nothing admits is not in ``gone``, and
            # its file is treated as any unfollowed author's is. Put in
            # ``gone`` before that test, a retraction would KEEP a locked file
            # of an author the reader had unfollowed, which unfollowing alone
            # removes: a record from the network deciding that a file stays.
            gone.add(target)
            report.withdrawn.append(label)
            continue
        placed.add(sha)
        admitted.add(installed_name(envelope))
        report.admitted.add(installed_name(envelope))
        if not write:
            # The caller asks only what the lists admit now (``report.admitted``).
            continue
        if not trusted:
            report.because[sha] = extra[sha]
        if family not in families:
            report.rejected.append(f"{label}: family cannot be shared")
            continue
        try:
            text = community_text(family, envelope["payload"], envelope["applies_to"])
        except OverlayError as exc:
            report.rejected.append(f"{label}: {exc}")
            continue
        if target.is_file():
            current = target.read_text(encoding="utf-8")
            # Unchanged, or the user vouched for it (``social vouch`` rewrites
            # its provenance line; deleting the line by hand counts too):
            # either way it stays as it is. A file that still says community is
            # ours to refresh.
            if current == text or not _still_community(current):
                report.unchanged += 1
                report.present.append((label, sha))
                continue
        user_config_mkdir(target.parent)
        user_config_write(target, text)
        report.installed.append(target)
        report.present.append((label, sha))
    if remove:
        _remove_unfollowed(followed, admitted, home, report, banned, gone, locked)
    return report


def is_followed(record: Envelope, followed: Set[str]) -> bool:
    """Whether the reader follows the record's author or the person it is for:
    following a person trusts what their agents sign (ADR-0067's ``for``)."""
    return record["author"] in followed or answerable(record) in followed


def is_refused(record: Envelope, refused: AbstractSet[str]) -> bool:
    """Whether a refused key signed the record, answers for it, or delegated
    to its signer at any step of its chain."""
    if not refused:
        return False
    keys = {record["author"], answerable(record)}
    keys.update(step["principal"] for step in record.get("delegation") or ())
    return not keys.isdisjoint(refused)


def _still_community(text: str) -> bool:
    """Whether an installed file still declares ``provenance: community``."""
    from hypergumbo_core.yaml_catalogs import declares_community

    try:
        return bool(declares_community(yaml.safe_load(text)))
    except yaml.YAMLError:
        return True


def _remove_unfollowed(followed: Set[str], admitted: Set[str], home: Path,
                       report: PullReport, banned: AbstractSet[str],
                       gone: AbstractSet[Path], locked: AbstractSet[str]) -> None:
    keep = {key[:8] for key in followed}
    for family in accepted_families():
        directory = home / str(channel(family))
        for path in sorted(directory.glob(f"{PREFIX}*.yaml")):
            # A file of picked rows is judged as the file they were picked from.
            origin = original_name(path.name)
            if origin in admitted:
                continue
            was_locked = origin in locked
            author8 = origin[len(PREFIX):].partition("--")[0]
            # A file a refused key signed goes even when its author prefix is a
            # followed key's (an agent the reader follows, for a person refused).
            if origin in banned:
                user_config_unlink(path, home)
                report.removed.append(path)
                report.removed_refused.append(path)
                if was_locked:
                    report.removed_locked.append(path)
                continue
            if path.with_name(origin) in gone:
                if was_locked:
                    report.kept_locked.append(path)
                    continue
                report.removed_withdrawn.append(path)
                if not _still_community(path.read_text(encoding="utf-8")):
                    report.removed_vouched.append(path)
            elif author8 in keep:
                continue
            elif was_locked:
                report.removed_locked.append(path)
            user_config_unlink(path, home)
            report.removed.append(path)
