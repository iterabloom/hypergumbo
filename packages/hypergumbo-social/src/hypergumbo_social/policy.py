# SPDX-License-Identifier: AGPL-3.0-or-later
"""The reader's own install policy (ADR-0069 sections 5 and 6, rollout step 3).

``$XDG_CONFIG_HOME/hypergumbo/social/policy.toml`` says which assertions
``pull`` installs besides those signed by followed keys. Without the file, or
with an empty one, ``pull`` installs what followed keys sign, what the reader
adopted (``social adopt``) and nothing else:
today's behaviour, and the default ADR-0069 answer 1 chose. Following is still
the trusted-keys input and keeps its meaning; the policy can only add to it.

THE FILE::

    # Whose evidence counts. "follows" stands for every key you follow.
    evidence_keys = ["follows", "<64 hex>"]

    # Each rule tests ONE evidence record. An assertion installs when some
    # record about it, signed by an evidence key, passes a rule.
    [[rule]]
    method = "dead-code-before-after"     # default
    min_disclosure = "contextual"         # default; minimal < quantitative <
                                          # contextual < sanitized < full
    conclusions = ["supports"]            # default: the signer's reading
    removed_at_least = 1                  # default: candidates removed
    max_true_findings_lost = 0            # default
    max_added = 0                         # optional; no limit when absent
    other_author = true                   # default: the record and the
                                          # assertion answer to different persons
    veto_true_findings_lost = true        # default: see below

NEVER A COUNT OF RECORDS (owner ruling, 2026-12-20). A rule passes or fails on
one record's observations. Nothing here counts, sums or ranks records or
conclusions. The one test across records is the veto: with
``veto_true_findings_lost`` a rule does not install an assertion when any
record about it from an evidence key observed a true finding lost, because one
credible report of hidden real dead code outweighs reports that saw none.

BUCKETS ARE READ CONSERVATIVELY. A rounded count is a range, so a lower limit
(``removed_at_least``) is tested against the range's low end and an upper limit
(``max_*``) against its high end: a rule passes only when every value the
range allows would pass. ``[10001, null]`` has no high end and fails any upper
limit.

Evidence from keys outside ``evidence_keys`` is shown by ``pull`` and
``suggest`` and counts for nothing here, because keys cost nothing to make
(ADR-0069 section 8). A record its signer has withdrawn is left out before
:func:`decide` is asked (``pull.standing``): it admits and vetoes nothing. Everything installed is still stamped
``provenance: community``; the policy decides what enters the community tier,
never what is vouched for.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import AbstractSet, Any, Dict, FrozenSet, List, Mapping, Optional, Set, Tuple

from .envelope import Envelope, record_sha256
from .evidence import CONCLUSIONS, DISCLOSURE, METHODS
from .identity import is_public_key_hex
from .lists import ListError
from .roles import answerable, signed_by

try:
    import tomllib
except ImportError:  # pragma: no cover - py3.10 fallback
    import tomli as tomllib

__all__ = [
    "Policy", "Rule", "contradicts", "decide", "describe_policy", "load_policy", "passes",
]

LEVELS = tuple(DISCLOSURE)  # minimal ... full, in order


@dataclass(frozen=True)
class Rule:
    method: str = METHODS[0]
    min_disclosure: str = "contextual"
    conclusions: Tuple[str, ...] = ("supports",)
    removed_at_least: int = 1
    max_true_findings_lost: int = 0
    max_added: Optional[int] = None
    other_author: bool = True
    veto_true_findings_lost: bool = True


@dataclass(frozen=True)
class Policy:
    evidence_keys: FrozenSet[str] = frozenset()
    follows_count: bool = False  # "follows" is in evidence_keys
    rules: Tuple[Rule, ...] = field(default_factory=tuple)

    def counts_evidence_from(self, record: Mapping[str, Any], followed: Set[str]) -> bool:
        """Whether a record's signer, or the person it is for, is an evidence key."""
        keys = {record["author"], answerable(record)}
        return bool(keys & self.evidence_keys) or (self.follows_count and bool(keys & followed))


def _rule(raw: Any, where: str) -> Rule:
    if not isinstance(raw, dict):
        raise ListError(f"{where} must be a table")
    known = {f.name for f in fields(Rule)}
    unknown = sorted(set(raw) - known)
    if unknown:
        raise ListError(f"{where}: unknown setting(s) {', '.join(unknown)}")
    values: Dict[str, Any] = dict(raw)
    if values.get("method", METHODS[0]) not in METHODS:
        raise ListError(f"{where}: method must be one of {', '.join(METHODS)}")
    if values.get("min_disclosure", "contextual") not in LEVELS:
        raise ListError(f"{where}: min_disclosure must be one of {', '.join(LEVELS)}")
    conclusions = values.get("conclusions", ["supports"])
    if (not isinstance(conclusions, list) or not conclusions
            or any(c not in CONCLUSIONS for c in conclusions)):
        raise ListError(f"{where}: conclusions must list some of {', '.join(CONCLUSIONS)}")
    values["conclusions"] = tuple(conclusions)
    for name in ("removed_at_least", "max_true_findings_lost", "max_added"):
        value = values.get(name, 0)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ListError(f"{where}: {name} must be a whole number, 0 or more")
    for name in ("other_author", "veto_true_findings_lost"):
        if not isinstance(values.get(name, True), bool):
            raise ListError(f"{where}: {name} must be true or false")
    return Rule(**values)


def load_policy(path: Path) -> Policy:
    """The policy in ``path``; the default (follows only) when it is absent."""
    if not path.is_file():
        return Policy()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ListError(f"{path} is not valid TOML ({exc})") from exc
    unknown = sorted(set(data) - {"evidence_keys", "rule"})
    if unknown:
        raise ListError(f"{path}: unknown setting(s) {', '.join(unknown)}")
    keys = data.get("evidence_keys", [])
    if not isinstance(keys, list):
        raise ListError(f"{path}: evidence_keys must be a list")
    for key in keys:
        if key != "follows" and not is_public_key_hex(key):
            raise ListError(f"{path}: evidence key {key!r} is not a public key or \"follows\"")
    rules = data.get("rule", [])
    if not isinstance(rules, list):
        raise ListError(f"{path}: rules are written [[rule]]")
    return Policy(
        evidence_keys=frozenset(k for k in keys if k != "follows"),
        follows_count="follows" in keys,
        rules=tuple(_rule(r, f"{path} rule {i}") for i, r in enumerate(rules, 1)))


def passes(rule: Rule, record: Envelope, assertion: Envelope) -> bool:
    """Whether one record's observations pass one rule."""
    obs = record["observations"]
    if (record["method"] != rule.method or not obs["executed"]
            or LEVELS.index(record["disclosure"]) < LEVELS.index(rule.min_disclosure)
            or record["conclusion"] not in rule.conclusions
            or (rule.other_author and answerable(record) == answerable(assertion))):
        return False
    counts = obs["counts"]
    if counts is None:  # every rule limits true findings lost, which needs counts
        return False
    limits = [("true_findings_lost", rule.max_true_findings_lost)]
    if rule.max_added is not None:
        limits.append(("added", rule.max_added))
    if counts["removed"][0] < rule.removed_at_least:
        return False
    return all(counts[key][1] is not None and counts[key][1] <= limit
               for key, limit in limits)


def _lost_a_true_finding(record: Envelope) -> bool:
    counts = record["observations"]["counts"]
    return counts is not None and counts["true_findings_lost"][0] >= 1


def contradicts(record: Envelope) -> bool:
    """Whether a record speaks against its assertion: its signer concluded so,
    or it observed a true finding lost."""
    return record["conclusion"] == "contradicts" or _lost_a_true_finding(record)


def decide(
    policy: Policy, assertions: Mapping[Tuple[str, str], Envelope],
    evidence: Mapping[str, Envelope], followed: Set[str],
    refused: AbstractSet[str] = frozenset(),
) -> Dict[str, str]:
    """Assertion hash -> why the policy installs it, for every assertion an
    evidence rule admits. Followed keys are not listed here; ``pull`` installs
    their assertions as it always has.

    A key in ``refused`` (``lists.py``, REFUSED) takes no part: its evidence
    neither admits nor vetoes, and an assertion is admitted only through a
    copy that no refused key signed."""
    from .pull import evidence_by_subject, is_refused

    counted = {h: r for h, r in evidence.items()
               if policy.counts_evidence_from(r, followed) and not is_refused(r, refused)}
    grouped = evidence_by_subject(counted)
    chosen: Dict[str, str] = {}
    for (_author, sha), assertion in sorted(assertions.items()):
        records = grouped.get(sha, [])
        if sha in chosen or not records or is_refused(assertion, refused):
            continue
        for number, rule in enumerate(policy.rules, 1):
            if rule.veto_true_findings_lost and any(map(_lost_a_true_finding, records)):
                continue
            hit = next((r for r in records if passes(rule, r, assertion)), None)
            if hit is not None:
                chosen[sha] = (f"policy rule {number}: evidence {record_sha256(hit)[:8]} "
                               f"by {signed_by(hit)}")
                break
    return chosen


def describe_policy(policy: Policy) -> List[str]:
    """The effective policy, one line per input."""
    lines = ["trusted keys: the keys you follow"]
    keys = sorted(policy.evidence_keys)
    if policy.follows_count:
        keys.insert(0, "the keys you follow")
    lines.append("evidence keys: " + (", ".join(keys) if keys else "none"))
    if not policy.rules:
        lines.append("evidence rules: none (only followed keys' assertions install)")
    for number, rule in enumerate(policy.rules, 1):
        lines.append(
            f"rule {number}: a {rule.method} record at {rule.min_disclosure} or more, "
            f"read as {'/'.join(rule.conclusions)}, removed at least "
            f"{rule.removed_at_least}, true findings lost at most "
            f"{rule.max_true_findings_lost}"
            + (f", added at most {rule.max_added}" if rule.max_added is not None else "")
            + ("; not the assertion's own author" if rule.other_author else "")
            + ("; vetoed by any record that lost a true finding"
               if rule.veto_true_findings_lost else ""))
    return lines
