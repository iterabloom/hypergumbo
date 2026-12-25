# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shareable families, validation through core's loaders, the community stamp."""

from __future__ import annotations

import pytest
import yaml

from hypergumbo_social.families import (
    VALIDATORS,
    OverlayError,
    accepted_families,
    stamp_community,
    validate_overlay,
)

from social_helpers import SAMPLE_FILES, sample_overlay


def test_every_accepted_family_has_a_validator_and_a_sample():
    assert set(accepted_families()) == set(VALIDATORS) == set(SAMPLE_FILES)


@pytest.mark.parametrize("family", sorted(SAMPLE_FILES))
def test_each_family_accepts_its_shipped_sample(family):
    validate_overlay(family, sample_overlay(family))


@pytest.mark.parametrize("family", sorted(SAMPLE_FILES))
def test_each_family_refuses_a_malformed_overlay(family):
    with pytest.raises(OverlayError, match="does not load"):
        validate_overlay(family, "- just\n- a list\n")


def test_dataflow_rows_must_be_mappings():
    with pytest.raises(OverlayError, match="list of mappings"):
        validate_overlay("dataflow_patterns", "language: python\nlibrary_patterns: [1, 2]\n")


def test_non_extensible_family_is_refused():
    with pytest.raises(OverlayError, match="cannot be shared"):
        validate_overlay("cfg_nodes", "a: 1\n")


@pytest.mark.parametrize("given", [
    "provenance: builtin\nid: x\n", "id: x\n", "provenance: community\nid: x\n",
])
def test_stamp_always_yields_community_first(given):
    out = stamp_community(given)
    data = yaml.safe_load(out)
    assert data == {"provenance": "community", "id": "x"}
    assert next(iter(data)) == "provenance"
    assert out.startswith("# Installed by `hypergumbo social pull`")


@pytest.mark.parametrize("bad,match", [("[1]", "not a YAML mapping"), ("a: [", "not YAML")])
def test_stamp_refuses_non_mappings(bad, match):
    with pytest.raises(OverlayError, match=match):
        stamp_community(bad)


@pytest.mark.parametrize("family", sorted(SAMPLE_FILES))
def test_stamped_sample_still_loads(family):
    validate_overlay(family, stamp_community(sample_overlay(family)))
