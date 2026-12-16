# SPDX-License-Identifier: MPL-2.0
"""What setup tells a repository about ``needs_human_review`` and stopping.

The suggestion ``htrac setup`` prints for a missing ``human_review_status``
concept says whether the status blocks an agent from stopping, and that must
be what the config says (``stop_hook.blocking_statuses``), not a fixed
"does NOT block".
"""

from __future__ import annotations

from hypergumbo_tracker.models import KindConfig, TrackerConfig
from hypergumbo_tracker.setup import TRACKER_CONCEPTS, concept_suggestion


def _review_config(blocking: list[str]) -> TrackerConfig:
    return TrackerConfig(
        kinds={"work_item": KindConfig(prefix="WI")},
        statuses=["todo_hard", "needs_human_review", "done"],
        blocking_statuses=blocking,
        resolved_statuses=["done"],
    )


def test_needs_human_review_suggestion_says_it_does_not_block() -> None:
    text = concept_suggestion("human_review_status", _review_config(["todo_hard"]))
    assert "does NOT block stopping" in text


def test_needs_human_review_suggestion_says_it_blocks_when_listed() -> None:
    text = concept_suggestion(
        "human_review_status",
        _review_config(["todo_hard", "needs_human_review"]),
    )
    assert "does NOT block" not in text
    assert "BLOCKS stopping" in text
    assert "stop_hook.blocking_statuses" in text


def test_every_other_concept_suggestion_is_its_fixed_text() -> None:
    config = _review_config(["todo_hard"])
    for name, concept in TRACKER_CONCEPTS.items():
        if name != "human_review_status":
            assert concept_suggestion(name, config) == concept["suggestion"]


def test_the_concept_description_makes_no_blocking_claim() -> None:
    description = TRACKER_CONCEPTS["human_review_status"]["description"]
    assert "blocking" not in description
