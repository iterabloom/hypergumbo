# SPDX-License-Identifier: AGPL-3.0-or-later
"""Evidence records: one signed report of one experiment about one assertion.

ADR-0069 section 3. A record never changes the assertion it is about; it sits
beside it in the mirrors at ``evidence/<subject>/<record hash>.json`` and a
reader weighs it with their own policy. Besides the common fields
(``envelope.py``) a record has exactly these::

    subject       the assertion's hash
    evidence_v    1, the version of the fields below
    method        what was run; "dead-code-before-after" is the first
    disclosure    "minimal", "quantitative", "contextual", "sanitized" or "full"
    conclusion    the signer's reading of this one run: "supports",
                  "contradicts", "boundary" or "inconclusive"
    observations  {"executed", "counts", "counts_form", "adjudication",
                   "limitations"}
    environment   {"hypergumbo_version", "catalogue_state", "command"} or null
    observed      the applies_to conditions that held where it ran, or null
    reproduction  a small made-up reproduction (text), or null
    repository    {"url", "commit"}, or null
    catalogue     the catalogue files the run rested on: {"form", "files"},
                  or null

WHAT EACH DISCLOSURE LEVEL CARRIES (:data:`DISCLOSURE`). A field a level does
not carry is null, and a level must carry the fields it lists, so the field
set never varies and a reader can tell "not disclosed" from "absent":

============  ======  ============  ===========  ============  ==========  =========
level         counts  environment   observed     reproduction  repository  catalogue
============  ======  ============  ===========  ============  ==========  =========
minimal       null    null          null         null          null        null
quantitative  bucket  null          null         null          null        null
contextual    bucket  yes           yes          null          null        counted
sanitized     exact   yes           yes          yes           null        named
full          exact   yes           yes          null          yes         named
============  ======  ============  ===========  ============  ==========  =========

COUNTS ARE ROUNDED BEFORE SIGNING (ADR-0069 answer 4). A signed exact number
on an append-only relay can never be taken back, so at ``quantitative`` and
``contextual`` every count is put in a 1-2-5 bucket here, before the record
is signed: ``[0, 0]``, ``[1, 2]``, ``[3, 5]``, ``[6, 10]``, ``[11, 20]`` ... up
to ``[5001, 10000]`` and ``[10001, null]``. Zero stays exact, so "no true
findings lost" survives rounding. ``sanitized`` (made-up code) and ``full``
(the repository is already named) keep exact counts, written ``[n, n]``. At
``contextual``, ``observed`` lists only conditions the subject assertion's
own ``applies_to`` names, so a record does not leak a private repository's
other dependencies.

NOT A RATING (owner ruling, 2026-12-20). ``conclusion`` is a statement about
one run. Nothing in this package counts, sums or ranks conclusions.

WHAT THE RUN RESTED ON (``catalogue``). ``environment`` names the shipped
catalogue by the hypergumbo version and the family's shipped state; the rest
of what the analysis read is the files in the user's analysis channels
(``experiment.catalogue_files``), each with its tier as core's
``verify-claims`` gives it. ``named`` lists each one: a file ``pull`` wrote
for a stored assertion by that assertion's hash, any other by the sha256 of
its bytes, so a reader can see exactly which shared overlays the run had
installed besides the subject. ``counted`` gives only how many files of each
family and tier, because the named list is a fingerprint: the community
files say whom the signer follows, and a hash of one of their own files is
the same under every key they sign with, which would link the separate keys
ADR-0069 answer 4 recommends for separate private repositories. No level
carries a file's name or path. ``files: []`` says the run read no channel
file, which ``null`` (not disclosed) does not. The subject's own file is
not listed: the second run adds it to these.

FREE TEXT. ``limitations`` (at most 500 characters) is the one place a signer
writes prose, so :func:`privacy_warnings` names anything in it shaped like an
email address, a URL, an absolute path or a home directory, for the command
line to show before the user agrees. Nothing is removed silently: the text is
theirs. The whole record also goes through the secret scan before signing
(``secret_scan.py``).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .applies_to import AppliesToError
from .applies_to import validate as validate_applies_to
from .envelope import (
    KIND_EVIDENCE,
    Envelope,
    EnvelopeError,
    assertion_sha256,
    is_sha256,
    record_sha256,
    sign_record,
)
from .identity import Identity
from .roles import signed_by

__all__ = [
    "CATALOGUE_FORM",
    "CONCLUSIONS",
    "COUNT_KEYS",
    "DISCLOSURE",
    "FIELDS",
    "METHODS",
    "bucket",
    "build_evidence",
    "check_body",
    "describe",
    "evidence_body",
    "free_text",
    "privacy_warnings",
]

FIELDS = frozenset({
    "subject", "evidence_v", "method", "disclosure", "conclusion",
    "observations", "environment", "observed", "reproduction", "repository",
    "catalogue",
})
EVIDENCE_VERSION = 1
METHODS = ("dead-code-before-after",)
CONCLUSIONS = ("supports", "contradicts", "boundary", "inconclusive")
ADJUDICATION_METHODS = ("mechanical", "human", "agent")
COUNT_KEYS = ("before", "after", "removed", "added", "true_findings_lost",
              "reviewed", "reviewed_of")
#: level -> (counts form or None, environment, observed, reproduction, repository)
DISCLOSURE: Dict[str, Tuple[Optional[str], bool, bool, bool, bool]] = {
    "minimal": (None, False, False, False, False),
    "quantitative": ("bucketed-125", False, False, False, False),
    "contextual": ("bucketed-125", True, True, False, False),
    "sanitized": ("exact", True, True, True, False),
    "full": ("exact", True, True, False, True),
}
#: level -> how much of the run's catalogue files it carries (see the module
#: docstring): None, "counted" (per family and tier) or "named" (each file)
CATALOGUE_FORM: Dict[str, Optional[str]] = {
    "minimal": None,
    "quantitative": None,
    "contextual": "counted",
    "sanitized": "named",
    "full": "named",
}
#: the tiers a channel file can have; built-in files are named by the version
CATALOGUE_FILE_TIERS = ("community", "yours", "in_repo")
#: at most this many files are named, so a record stays under the relays'
#: 8 KiB evidence cap; a run that read more is published at contextual
MAX_CATALOGUE_FILES = 30
MAX_LIMITATIONS = 500
MAX_TEXT = 200
MAX_REPRODUCTION = 4000

_FAMILY_RE = re.compile(r"\A[a-z][a-z0-9_]{0,63}\Z")
_EDGES = (0, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000)
_PRIVATE = (
    ("an email address", re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")),
    ("a URL", re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I)),
    ("a home directory", re.compile(r"(~|\$HOME)/\S*|/(home|Users)/\S+")),
    ("an absolute path", re.compile(r"(?<![\w.])/(?:[\w.-]+/)+[\w.-]*|\b[A-Z]:\\\S+")),
)


def bucket(n: int) -> List[Optional[int]]:
    """``n`` as its 1-2-5 bucket ``[low, high]``; zero stays ``[0, 0]``."""
    if n < 0:
        raise ValueError("counts are never negative")
    low = 0
    for edge in _EDGES:
        if n <= edge:
            return [low, edge]
        low = edge + 1
    return [low, None]


def privacy_warnings(text: str) -> List[str]:
    """What in ``text`` looks like contact details or a path, one line each."""
    found: List[str] = []
    seen: List[str] = []
    for label, pattern in _PRIVATE:
        m = pattern.search(text)
        if m and not any(m.group(0) in earlier for earlier in seen):
            seen.append(m.group(0))
            found.append(f"{label}: {m.group(0)!r}")
    return found


def _counts(form: Optional[str], counts: Optional[Mapping[str, int]]) -> Any:
    if form is None:
        return None
    if counts is None or set(counts) != set(COUNT_KEYS):
        raise EnvelopeError(f"counts must give exactly {', '.join(COUNT_KEYS)}")
    if form == "exact":
        return {k: [int(counts[k]), int(counts[k])] for k in COUNT_KEYS}
    return {k: bucket(int(counts[k])) for k in COUNT_KEYS}


def evidence_body(
    subject: Mapping[str, Any], *,
    disclosure: str, conclusion: str, executed: bool,
    counts: Optional[Mapping[str, int]], adjudication: str, adjudication_detail: str,
    limitations: str = "", environment: Optional[Mapping[str, str]] = None,
    observed: Optional[Sequence[Mapping[str, str]]] = None,
    reproduction: Optional[str] = None, repository: Optional[Mapping[str, str]] = None,
    method: str = METHODS[0],
    catalogue: Optional[Sequence[Mapping[str, str]]] = None,
) -> Dict[str, Any]:
    """The unsigned fields of a record about the assertion ``subject``,
    carrying only what ``disclosure`` allows (see :data:`DISCLOSURE`). Counts
    are given exact and rounded here, before anything signs them, where the
    level says so. ``catalogue`` is every file the run rested on, named
    (``experiment.catalogue_files``); a level that carries it requires it, and
    counts it or names it here (:data:`CATALOGUE_FORM`)."""
    if disclosure not in DISCLOSURE:
        raise EnvelopeError(f"disclosure must be one of {', '.join(DISCLOSURE)}")
    form, has_env, has_observed, has_repro, has_repo = DISCLOSURE[disclosure]
    named = [dict(c) for c in subject["applies_to"]]
    kept_observed = None
    if has_observed:
        kept_observed = [dict(c) for c in (observed or [])]
        if disclosure == "contextual":
            kept_observed = [c for c in kept_observed if c in named]
    body = {
        "subject": assertion_sha256(subject),
        "evidence_v": EVIDENCE_VERSION,
        "method": method,
        "disclosure": disclosure,
        "conclusion": conclusion,
        "observations": {
            "executed": executed,
            "counts": _counts(form, counts),
            "counts_form": form,
            "adjudication": {"method": adjudication, "detail": adjudication_detail},
            "limitations": limitations,
        },
        "environment": dict(environment) if has_env and environment is not None else None,
        "observed": kept_observed,
        "reproduction": reproduction if has_repro else None,
        "repository": dict(repository) if has_repo and repository is not None else None,
        "catalogue": _catalogue(CATALOGUE_FORM[disclosure], catalogue),
    }
    return body


def _catalogue(form: Optional[str],
               files: Optional[Sequence[Mapping[str, str]]]) -> Optional[Dict[str, Any]]:
    if form is None:
        return None
    if files is None:
        raise EnvelopeError("this disclosure level says which catalogue files the run "
                            "rested on; give them")
    named = sorted((dict(f) for f in files), key=_file_key)
    if form == "named":
        # Two channel files with the same bytes are one entry: the record
        # names what the run read, not how many copies of it there were.
        named = list({_file_key(f): f for f in named}.values())
        if len(named) > MAX_CATALOGUE_FILES:
            raise EnvelopeError(
                f"the run rested on {len(named)} catalogue files and a record names at "
                f"most {MAX_CATALOGUE_FILES}; contextual disclosure counts them instead")
        return {"form": form, "files": named}
    counted: Dict[Tuple[str, str], int] = {}
    for f in named:
        key = (f["family"], f["tier"])
        counted[key] = counted.get(key, 0) + 1
    return {"form": form, "files": [{"family": fam, "tier": tier, "count": n}
                                    for (fam, tier), n in sorted(counted.items())]}


def _file_key(f: Mapping[str, Any]) -> Tuple[str, ...]:
    return (str(f.get("family")), str(f.get("tier")),
            str(f.get("assertion", "")), str(f.get("sha256", "")))


def build_evidence(
    identity: Identity, body: Mapping[str, Any], created_day: Optional[str] = None,
    *, role: str = "person", delegation: Sequence[Mapping[str, Any]] = (),
) -> Envelope:
    """Sign ``body`` (from :func:`evidence_body`) as an evidence record."""
    return sign_record(identity, KIND_EVIDENCE, body, created_day, role=role,
                       delegation=delegation)


def free_text(body: Mapping[str, Any]) -> List[Tuple[str, str]]:
    """Every piece of text in a record that a person wrote, as (label, text),
    for the secret scan."""
    obs = body["observations"]
    pieces = [("limitations", obs["limitations"]),
              ("adjudication detail", obs["adjudication"]["detail"])]
    for name in ("environment", "repository"):
        for key, value in sorted((body[name] or {}).items()):
            pieces.append((f"{name}.{key}", value))
    if body["reproduction"]:
        pieces.append(("the reproduction", body["reproduction"]))
    return pieces


def _count(pair: Sequence[Optional[int]]) -> str:
    low, high = pair[0] or 0, pair[1]
    if high is None:
        return f"more than {low - 1}"
    return str(low) if low == high else f"{low}-{high}"


def describe(record: Envelope) -> str:
    """One record as one line: what was run and what was seen, never a score."""
    obs = record["observations"]
    parts = [f"{record_sha256(record)[:8]} by {signed_by(record)}",
             record["method"], f"disclosure {record['disclosure']}"]
    if not obs["executed"]:
        parts.append("not run")
    elif obs["counts"] is not None:
        c = obs["counts"]
        parts.append(f"removed {_count(c['removed'])}, added {_count(c['added'])}, "
                     f"true findings lost {_count(c['true_findings_lost'])} "
                     f"({_count(c['reviewed'])} of {_count(c['reviewed_of'])} reviewed, "
                     f"{obs['adjudication']['method']})")
    cat = record["catalogue"]
    if cat is not None:
        per_tier: Dict[str, int] = {}
        for f in cat["files"]:
            per_tier[f["tier"]] = per_tier.get(f["tier"], 0) + f.get("count", 1)
        parts.append("rested on " + (", ".join(
            f"{n} {tier}" for tier, n in sorted(per_tier.items()))
            or "no") + " catalogue file(s) besides the subject")
    parts.append(f"their reading: {record['conclusion']}")
    return "; ".join(parts)


def _text(value: Any, name: str, limit: int, empty_ok: bool = True) -> None:
    if not isinstance(value, str) or len(value) > limit or (not empty_ok and not value):
        raise EnvelopeError(f"{name} must be text of at most {limit} characters")


def _check_counts(counts: Any, form: Optional[str]) -> None:
    if form is None:
        if counts is not None:
            raise EnvelopeError("this disclosure level carries no counts")
        return
    if not isinstance(counts, dict) or set(counts) != set(COUNT_KEYS):
        raise EnvelopeError(f"counts must give exactly {', '.join(COUNT_KEYS)}")
    for key, pair in counts.items():
        ok = (isinstance(pair, list) and len(pair) == 2
              and isinstance(pair[0], int) and not isinstance(pair[0], bool) and pair[0] >= 0)
        if ok and form == "exact":
            ok = pair[1] == pair[0]
        elif ok:
            ok = pair == bucket(pair[0])
        if not ok:
            raise EnvelopeError(f"count {key} is not a valid {form} value")


def check_body(envelope: Envelope) -> None:
    """Raise :class:`EnvelopeError` unless the evidence fields are valid."""
    if not is_sha256(envelope["subject"]):
        raise EnvelopeError("subject must be an assertion's sha256")
    if envelope["evidence_v"] != EVIDENCE_VERSION or isinstance(envelope["evidence_v"], bool):
        raise EnvelopeError("unsupported evidence_v")
    if envelope["method"] not in METHODS:
        raise EnvelopeError(f"method must be one of {', '.join(METHODS)}")
    if envelope["conclusion"] not in CONCLUSIONS:
        raise EnvelopeError(f"conclusion must be one of {', '.join(CONCLUSIONS)}")
    level = envelope["disclosure"]
    if level not in DISCLOSURE:
        raise EnvelopeError(f"disclosure must be one of {', '.join(DISCLOSURE)}")
    form, has_env, has_observed, has_repro, has_repo = DISCLOSURE[level]
    obs = envelope["observations"]
    if not isinstance(obs, dict) or set(obs) != {
            "executed", "counts", "counts_form", "adjudication", "limitations"}:
        raise EnvelopeError("observations has the wrong fields")
    if not isinstance(obs["executed"], bool):
        raise EnvelopeError("observations.executed must be true or false")
    if obs["counts_form"] != form:
        raise EnvelopeError(f"a {level} record's counts_form is {form!r}")
    _check_counts(obs["counts"], form)
    adj = obs["adjudication"]
    if (not isinstance(adj, dict) or set(adj) != {"method", "detail"}
            or adj["method"] not in ADJUDICATION_METHODS):
        raise EnvelopeError(
            f"adjudication must give a method ({', '.join(ADJUDICATION_METHODS)}) and detail")
    _text(adj["detail"], "adjudication.detail", MAX_TEXT)
    _text(obs["limitations"], "limitations", MAX_LIMITATIONS)
    env = envelope["environment"]
    if has_env:
        if (not isinstance(env, dict)
                or set(env) != {"hypergumbo_version", "catalogue_state", "command"}
                or not is_sha256(env["catalogue_state"])):
            raise EnvelopeError(
                "environment must give hypergumbo_version, catalogue_state (a sha256) "
                "and command")
        _text(env["hypergumbo_version"], "environment.hypergumbo_version", MAX_TEXT, False)
        _text(env["command"], "environment.command", MAX_TEXT, False)
    elif env is not None:
        raise EnvelopeError(f"a {level} record carries no environment")
    observed = envelope["observed"]
    if has_observed:
        if observed != []:
            try:
                validate_applies_to(observed)
            except AppliesToError as exc:
                raise EnvelopeError(f"observed: {exc}") from exc
    elif observed is not None:
        raise EnvelopeError(f"a {level} record carries no observed conditions")
    repro = envelope["reproduction"]
    if has_repro:
        _text(repro, "reproduction", MAX_REPRODUCTION, False)
    elif repro is not None:
        raise EnvelopeError(f"a {level} record carries no reproduction")
    repo = envelope["repository"]
    if has_repo:
        if not isinstance(repo, dict) or set(repo) != {"url", "commit"}:
            raise EnvelopeError("repository must give url and commit")
        _text(repo["url"], "repository.url", MAX_TEXT, False)
        _text(repo["commit"], "repository.commit", MAX_TEXT, False)
    elif repo is not None:
        raise EnvelopeError(f"a {level} record carries no repository")
    _check_catalogue(envelope["catalogue"], level)


def _check_catalogue(cat: Any, level: str) -> None:
    form = CATALOGUE_FORM[level]
    if form is None:
        if cat is not None:
            raise EnvelopeError(f"a {level} record carries no catalogue")
        return
    if (not isinstance(cat, dict) or set(cat) != {"form", "files"} or cat["form"] != form
            or not isinstance(cat["files"], list)):
        raise EnvelopeError(f"a {level} record's catalogue is {{form: {form!r}, files: [...]}}")
    files = cat["files"]
    if form == "named" and len(files) > MAX_CATALOGUE_FILES:
        raise EnvelopeError(f"a record names at most {MAX_CATALOGUE_FILES} catalogue files")
    for number, f in enumerate(files, 1):
        if not isinstance(f, dict):
            raise EnvelopeError("each catalogue file is an object")
        ident = set(f) - {"family", "tier"}
        if form == "counted":
            ok = (ident == {"count"} and isinstance(f["count"], int)
                  and not isinstance(f["count"], bool) and f["count"] >= 1)
        else:
            ok = len(ident) == 1 and ident <= {"assertion", "sha256"} and all(
                is_sha256(f[k]) for k in ident)
        if (not ok or not isinstance(f.get("family"), str)
                or not _FAMILY_RE.match(f["family"])
                or f.get("tier") not in CATALOGUE_FILE_TIERS):
            raise EnvelopeError(f"catalogue file number {number} is not a valid {form} entry")
    keys = [(f["family"], f["tier"]) if form == "counted" else _file_key(f) for f in files]
    if keys != sorted(set(keys)):
        raise EnvelopeError("catalogue files must be sorted and listed once each")
