# SPDX-License-Identifier: AGPL-3.0-or-later
"""applies_to: validation, the command-line form, name folding and matching."""

from __future__ import annotations

import pytest
from hypothesis import given, HealthCheck, settings
from hypothesis import strategies as st

from hypergumbo_social.applies_to import (
    AppliesToError,
    format_spec,
    match,
    normalize_name,
    parse_spec,
    validate,
)

SHA = "ab" * 32


@pytest.mark.parametrize("spec,condition", [
    ("package:pypi:pydantic:>=2,<3",
     {"kind": "package", "ecosystem": "pypi", "name": "pydantic", "versions": ">=2,<3"}),
    ("package:npm:@scope/x", {"kind": "package", "ecosystem": "npm", "name": "@scope/x",
                              "versions": ""}),
    ("package:go:a/b:v1.2-rc", {"kind": "package", "ecosystem": "go", "name": "a/b",
                                "versions": "v1.2-rc"}),
    ("runtime:python:>=3.10", {"kind": "runtime", "language": "python", "versions": ">=3.10"}),
    ("runtime:python", {"kind": "runtime", "language": "python", "versions": ""}),
    ("receiver:python:builtins.list",
     {"kind": "receiver", "language": "python", "type": "builtins.list"}),
    ("convention:c++", {"kind": "convention", "language": "c++"}),
    (f"fingerprint:{SHA}", {"kind": "fingerprint", "sha256": SHA}),
])
def test_parse_spec_and_format_spec_round_trip(spec, condition):
    assert parse_spec(spec) == condition
    assert parse_spec(format_spec(condition)) == condition


@pytest.mark.parametrize("spec,message", [
    ("nope:x", "unknown condition kind"),
    ("receiver:python", "write a receiver condition"),
    ("convention", "write a convention condition"),
    ("package:pip:x", "unknown ecosystem"),
    ("package:pypi:", "name must not be empty"),
    ("convention:Python", "malformed language"),
    ("fingerprint:AB", "lower-case hex"),
    ("runtime:python:" + "x" * 201, "at most 200"),
    ("package:maven:org.foo:bar:1.0", "versions must be"),
])
def test_parse_spec_refuses_by_name(spec, message):
    with pytest.raises(AppliesToError, match=message):
        parse_spec(spec)


@pytest.mark.parametrize("value,message", [
    ([], "1 to 16"),
    ("convention:python", "1 to 16"),
    ([{"kind": "convention", "language": "go"}] * 17, "1 to 16"),
    (["x"], "mapping with a 'kind'"),
    ([{"language": "go"}], "mapping with a 'kind'"),
    ([{"kind": "convention", "language": "go", "extra": "1"}], "exactly the fields"),
    ([{"kind": "convention", "language": 3}], "must be text"),
    ([{"kind": "convention", "language": "go"}, {"kind": "convention", "language": "go"}],
     "twice"),
])
def test_validate_refuses_by_name(value, message):
    with pytest.raises(AppliesToError, match=message):
        validate(value)


@pytest.mark.parametrize("eco,name,folded", [
    ("pypi", "Pydantic_Core", "pydantic-core"),
    ("pypi", "zope.interface", "zope-interface"),
    ("cargo", "Serde_JSON", "serde-json"),
    ("packagist", "Laravel/Framework", "laravel/framework"),
    ("rubygems", "Rails", "rails"),
    ("npm", "React", "React"),
    ("go", "github.com/A/b", "github.com/A/b"),
])
def test_names_fold_the_way_their_ecosystem_compares_them(eco, name, folded):
    assert normalize_name(eco, name) == folded


def test_match_names_its_basis_and_never_matches_a_fingerprint():
    conditions = [
        {"kind": "package", "ecosystem": "pypi", "name": "Pydantic", "versions": ">=2"},
        {"kind": "package", "ecosystem": "pypi", "name": "flask", "versions": ""},
        {"kind": "package", "ecosystem": "npm", "name": "react", "versions": ""},
        {"kind": "runtime", "language": "python", "versions": ">=3.10"},
        {"kind": "runtime", "language": "python", "versions": ""},
        {"kind": "receiver", "language": "python", "type": "builtins.list"},
        {"kind": "convention", "language": "go"},
        {"kind": "fingerprint", "sha256": SHA},
    ]
    found = match(conditions, {"pypi": {"pydantic", "flask"}}, {"python"})
    assert [(m.condition["kind"], m.basis) for m in found] == [
        ("package", "declared, versions not checked"),
        ("package", "declared"),
        ("runtime", "language detected, versions not checked"),
        ("runtime", "language detected"),
        ("receiver", "language detected"),
    ]


@settings(max_examples=60, deadline=None,
          suppress_health_check=[HealthCheck.too_slow])
@given(st.from_regex(r"\A[0-9A-Za-z.,<>=!~^*+-]{1,64}\Z"))
def test_any_versions_range_survives_the_command_line_form(versions):
    condition = {"kind": "package", "ecosystem": "pypi", "name": "x", "versions": versions}
    assert parse_spec(format_spec(condition)) == condition
