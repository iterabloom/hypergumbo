# SPDX-License-Identifier: MPL-2.0
"""The managed AGENTS.md block follows the config's kinds and statuses.

Agents copy its commands. Every command it shows must be one the tracker
accepts under the config it loads: the resolution example sets a status the
example's kind allows, and the Quick Reference creates the kinds the config
defines.
"""

from __future__ import annotations

import re

from hypergumbo_tracker.models import KindConfig, TrackerConfig
from hypergumbo_tracker.setup import render_managed_block_content


def _config(
    kinds: dict[str, KindConfig],
    statuses: list[str],
    blocking: list[str],
    resolved: list[str],
) -> TrackerConfig:
    return TrackerConfig(
        kinds=kinds, statuses=statuses,
        blocking_statuses=blocking, resolved_statuses=resolved,
    )


def _examples(block: str) -> list[tuple[str, str]]:
    """(id, status) of every ``htrac update <id> --status <s>`` in the block."""
    return re.findall(r"htrac update (\S+) --status (\w+)", block)


def test_the_example_status_is_one_its_kind_allows() -> None:
    """``resolved_statuses: [satisfied, done]``, work items cannot be satisfied."""
    config = _config(
        kinds={
            "work_item": KindConfig(
                prefix="WI", allowed_statuses=["todo_hard", "done"],
            ),
        },
        statuses=["todo_hard", "satisfied", "done"],
        blocking=["todo_hard"],
        resolved=["satisfied", "done"],
    )
    block = render_managed_block_content(config)
    examples = _examples(block)
    assert examples, block
    for item_id, status in examples:
        assert status == "done", (item_id, status)
    assert "`satisfied`, `done`" in block  # the resolved statuses, all named


def test_the_example_uses_the_first_kind_that_allows_a_resolution() -> None:
    config = _config(
        kinds={
            "invariant": KindConfig(prefix="INV", allowed_statuses=["violated"]),
            "bug": KindConfig(prefix="BUG"),
        },
        statuses=["violated", "todo_hard", "done"],
        blocking=["violated", "todo_hard"],
        resolved=["done"],
    )
    ids = {item_id for item_id, _ in _examples(render_managed_block_content(config))}
    assert ids == {"BUG-foo", "<ID>"}


def test_no_kind_allows_a_resolution_no_example() -> None:
    config = _config(
        kinds={"invariant": KindConfig(prefix="INV", allowed_statuses=["violated"])},
        statuses=["violated", "done"],
        blocking=["violated"],
        resolved=["done"],
    )
    block = render_managed_block_content(config)
    assert _examples(block) == []
    assert "Resolve item" not in block


def test_quick_reference_creates_the_configured_kinds() -> None:
    config = _config(
        kinds={"bug": KindConfig(prefix="BUG"), "epic_story": KindConfig(prefix="EP")},
        statuses=["todo_hard", "done"],
        blocking=["todo_hard"],
        resolved=["done"],
    )
    block = render_managed_block_content(config)
    assert "| `htrac add --kind bug ...` | Create bug |" in block
    assert "| `htrac add --kind epic_story ...` | Create epic story |" in block
    assert "--kind work_item" not in block
    assert "--kind invariant" not in block
    assert "INV-" not in block
    assert "WI-" not in block
