# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where an assertion holds: the ``applies_to`` conditions (ADR-0069 section 2).

An assertion states the domain it claims to hold in as a non-empty list of
conditions. Each condition is one of five kinds, chosen by what the assertion
is about rather than one version field on everything:

==============  ==========================================  ======================
kind            fields                                      example
==============  ==========================================  ======================
``package``     ``ecosystem``, ``name``, ``versions``        pypi pydantic >=2,<3
``runtime``     ``language``, ``versions``                  python >=3.10
``receiver``    ``language``, ``type``                      python builtins.list
``convention``  ``language``                                a naming rule
``fingerprint`` ``sha256``                                  one vendored file
==============  ==========================================  ======================

VERSIONS ARE OPAQUE (ADR-0069 answer 2). ``versions`` is the ecosystem's own
range syntax, copied as the author wrote it, or the empty string for "any
version". Nothing evaluates it yet: the profile reads dependency names, not
versions, so a match on a ``package`` condition is a name match and says so.

MATCHING (:func:`match`) compares a condition against what a repository
declares: ``package`` by (ecosystem, normalized name), ``runtime``,
``receiver`` and ``convention`` by language. ``fingerprint`` needs file
contents and never matches here. Each match carries its basis, which
``suggest`` shows and ``adopt`` records (ADR-0069 answer 5).

NO FREE TEXT. ``suggest`` prints the conditions of authors the reader does not
follow, and an AI agent may read that output. So ``name`` has the characters
its ecosystem allows in a package name, ``versions`` only letters, digits and
``.,<>=!~^*+-``, whatever the ecosystem, and ``type`` those of a code name;
none admits a space or a line break. A version range that needs any other
character (npm's ``>=1 <2``, Maven's ``[1.0,2.0)``) cannot be stated. An
error names the field and never repeats its value.

ON THE COMMAND LINE (:func:`parse_spec`) a condition is written
``kind:field:field...``, splitting on the first colons only::

    package:pypi:pydantic:>=2,<3
    runtime:python:>=3.10
    receiver:python:builtins.list
    convention:python
    fingerprint:<64 hex>
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from .fields import is_name

__all__ = [
    "CONDITION_FIELDS",
    "ECOSYSTEMS",
    "AppliesToError",
    "Match",
    "format_spec",
    "match",
    "normalize_name",
    "parse_spec",
    "validate",
]

#: kind -> its fields, in order (the order :func:`parse_spec` reads them).
CONDITION_FIELDS: Dict[str, Tuple[str, ...]] = {
    "package": ("ecosystem", "name", "versions"),
    "runtime": ("language", "versions"),
    "receiver": ("language", "type"),
    "convention": ("language",),
    "fingerprint": ("sha256",),
}
#: Ecosystems a ``package`` condition may name.
ECOSYSTEMS = ("cargo", "go", "maven", "npm", "packagist", "pypi", "rubygems")
MAX_CONDITIONS = 16
MAX_FIELD = 200

_SHA_RE = re.compile(r"\A[0-9a-f]{64}\Z")
_LANG_RE = re.compile(r"\A[a-z][a-z0-9_+#-]*\Z")
_WORD = r"[A-Za-z0-9][A-Za-z0-9._-]*"
#: What a package name may be, by ecosystem. ``maven`` takes a group, an
#: artifact or both; ``packagist`` also the platform names (``ext-json``).
_NAME_RES: Dict[str, "re.Pattern[str]"] = {
    ecosystem: re.compile(rf"\A(?:{pattern})\Z") for ecosystem, pattern in {
        "cargo": r"[A-Za-z0-9][A-Za-z0-9_-]*",
        "go": r"[A-Za-z0-9][A-Za-z0-9._~/-]*",
        "maven": rf"{_WORD}(?::{_WORD})?",
        "npm": r"(?:@[A-Za-z0-9~-][A-Za-z0-9._~-]*/)?[A-Za-z0-9~-][A-Za-z0-9._~-]*",
        "packagist": rf"(?:{_WORD}/)?{_WORD}",
        "pypi": _WORD,
        "rubygems": _WORD,
    }.items()
}
_VERSIONS_RE = re.compile(r"\A[0-9A-Za-z.,<>=!~^*+-]{0,64}\Z")
_PEP503 = re.compile(r"[-_.]+")


class AppliesToError(ValueError):
    """A condition is malformed."""


def _check(condition: Any) -> None:
    if not isinstance(condition, dict) or "kind" not in condition:
        raise AppliesToError("a condition must be a mapping with a 'kind'")
    kind = condition["kind"]
    if not isinstance(kind, str) or kind not in CONDITION_FIELDS:
        raise AppliesToError(f"unknown condition kind; one of {', '.join(CONDITION_FIELDS)}")
    fields = CONDITION_FIELDS[kind]
    if set(condition) != {"kind", *fields}:
        raise AppliesToError(f"a {kind} condition has exactly the fields {', '.join(fields)}")
    for name in fields:
        value = condition[name]
        if not isinstance(value, str) or len(value) > MAX_FIELD:
            raise AppliesToError(f"{kind} {name} must be text of at most {MAX_FIELD} characters")
        if name != "versions" and not value:
            raise AppliesToError(f"{kind} {name} must not be empty")
    if kind == "package":
        if condition["ecosystem"] not in ECOSYSTEMS:
            raise AppliesToError(f"unknown ecosystem; one of {', '.join(ECOSYSTEMS)}")
        if not _NAME_RES[condition["ecosystem"]].match(condition["name"]):
            raise AppliesToError(
                f"package name must be a {condition['ecosystem']} package's name")
    if "language" in condition and not _LANG_RE.match(condition["language"]):
        raise AppliesToError(f"malformed language in a {kind} condition")
    if "versions" in condition and not _VERSIONS_RE.match(condition["versions"]):
        raise AppliesToError(
            f"{kind} versions must be a version range of at most 64 characters, "
            "without spaces")
    if "type" in condition and not is_name(condition["type"]):
        raise AppliesToError(f"{kind} type must be a type's name, without spaces")
    if kind == "fingerprint" and not _SHA_RE.match(condition["sha256"]):
        raise AppliesToError("a fingerprint is a sha256 in lower-case hex")


def validate(conditions: Any) -> None:
    """Raise :class:`AppliesToError` unless ``conditions`` is a valid list."""
    if not isinstance(conditions, list) or not 1 <= len(conditions) <= MAX_CONDITIONS:
        raise AppliesToError(f"applies_to must list 1 to {MAX_CONDITIONS} conditions")
    for condition in conditions:
        _check(condition)
    if len({tuple(sorted(c.items())) for c in conditions}) != len(conditions):
        raise AppliesToError("applies_to lists a condition twice")


def parse_spec(spec: str) -> Dict[str, str]:
    """``kind:field:...`` from the command line, as a checked condition."""
    kind, _, rest = spec.partition(":")
    fields = CONDITION_FIELDS.get(kind)
    if fields is None:
        raise AppliesToError(f"unknown condition kind {kind!r}; one of {', '.join(CONDITION_FIELDS)}")
    parts = rest.split(":", len(fields) - 1) if rest else []
    if fields[-1] == "versions" and len(parts) == len(fields) - 1:
        parts.append("")
    if len(parts) != len(fields):
        raise AppliesToError(f"write a {kind} condition as {kind}:{':'.join(fields)}")
    condition = {"kind": kind, **dict(zip(fields, parts, strict=True))}
    _check(condition)
    return condition


def format_spec(condition: Mapping[str, str]) -> str:
    """A condition written back the way :func:`parse_spec` reads it."""
    kind = condition["kind"]
    values = [condition[f] for f in CONDITION_FIELDS[kind]]
    if values[-1] == "" and CONDITION_FIELDS[kind][-1] == "versions":
        values.pop()
    return ":".join([kind, *values])


def normalize_name(ecosystem: str, name: str) -> str:
    """A package name as its ecosystem compares names."""
    if ecosystem == "pypi":
        return _PEP503.sub("-", name).lower()
    if ecosystem == "cargo":
        return name.replace("_", "-").lower()
    if ecosystem in ("packagist", "rubygems"):
        return name.lower()
    return name  # npm, go and maven names are compared as written


@dataclass(frozen=True)
class Match:
    condition: Mapping[str, str]
    basis: str  # what the match rests on, shown to the reader


def match(
    conditions: Sequence[Mapping[str, str]],
    dependencies: Mapping[str, Set[str]],
    languages: Set[str],
) -> List[Match]:
    """The conditions a repository meets, each with the basis of the match.

    ``dependencies`` maps an ecosystem to the normalized names the repository
    declares; ``languages`` are the languages the profile detected.
    """
    found: List[Match] = []
    for condition in conditions:
        basis: Optional[str] = None
        kind = condition["kind"]
        if kind == "package":
            eco = condition["ecosystem"]
            if normalize_name(eco, condition["name"]) in dependencies.get(eco, set()):
                basis = ("declared, versions not checked" if condition["versions"]
                         else "declared")
        elif kind == "runtime" and condition["language"] in languages:
            basis = ("language detected, versions not checked" if condition["versions"]
                     else "language detected")
        elif kind in ("receiver", "convention") and condition["language"] in languages:
            basis = "language detected"
        if basis is not None:
            found.append(Match(condition, basis))
    return found
