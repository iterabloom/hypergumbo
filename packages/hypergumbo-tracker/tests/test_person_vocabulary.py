# SPDX-License-Identifier: MPL-2.0
"""The tracker's two roles, as ADR-0067 names them: person and agent.

A person is an account acting on its own behalf, an agent one acting on a
person's behalf. The person role is STORED as ``by: human`` and always will
be, so releases on either side of the rename read each other's ops; what a
reader sees says "person". These tests pin the three halves of that rule:

- the stored spelling is compared in one function (``models.is_person``), so
  the authority checks, the equal-clock tie-break and the unread scans cannot
  drift apart (an AST scan of the package source enforces it);
- readers see ``person`` / ``agent`` and "needs a person's review", while the
  values a reader types (``--status``, list columns, JSON) keep their stored
  names;
- the renamed Python names keep their former names as aliases.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from hypergumbo_tracker import models, store
from hypergumbo_tracker.cli import _format_item_full, _status_text
from hypergumbo_tracker.models import (
    AGENT,
    PERSON,
    CompiledItem,
    DiscussionEntry,
    is_person,
    role_label,
    status_label,
)

_SRC = Path(models.__file__).parent


class TestRoles:
    def test_the_stored_spellings_do_not_change(self) -> None:
        assert PERSON == "human"
        assert AGENT == "agent"

    def test_is_person(self) -> None:
        assert is_person("human")
        assert not is_person("agent")
        assert not is_person(None)
        assert not is_person("")
        assert not is_person("person")  # a reader's word, never stored

    def test_role_label(self) -> None:
        assert role_label("human") == "person"
        assert role_label("agent") == "agent"
        assert role_label("robot") == "robot"  # malformed stays visible
        assert role_label(None) == "unknown"

    def test_resolve_actor_returns_the_stored_spellings(self) -> None:
        by, _ = models.resolve_actor(["*"])
        assert by == AGENT
        by, _ = models.resolve_actor(["no-account-matches-this-*"])
        assert by == PERSON


class TestStatusLabels:
    def test_needs_human_review_reads_as_needs_a_persons_review(self) -> None:
        assert status_label("needs_human_review") == "needs a person's review"
        assert status_label("todo_hard") == "todo_hard"

    def test_show_prints_the_stored_name_first(self) -> None:
        """Scripts match ``status: [a-z_]+`` on ``show`` (scripts/lib's
        closure gate does), so the typed value leads."""
        assert _status_text("needs_human_review") == (
            "needs_human_review (needs a person's review)"
        )
        assert _status_text("done") == "done"

    def test_show_labels_status_and_authors(self) -> None:
        item = CompiledItem(
            id="WI-x", kind="work_item", title="T", status="needs_human_review",
            priority=2, discussion=[
                DiscussionEntry(by="human", actor="alice", at="2026-01-01T00:00:00Z",
                                message="please look"),
                DiscussionEntry(by="agent", actor="alice_agent",
                                at="2026-01-01T00:01:00Z", message="looked"),
            ],
        )
        out = _format_item_full(item)
        assert "status: needs_human_review (needs a person's review)" in out
        assert "alice (person): please look" in out
        assert "alice_agent (agent; for: not recorded): looked" in out
        assert "(human)" not in out


class TestAliases:
    def test_error_alias(self) -> None:
        assert store.HumanAuthorityError is store.PersonAuthorityError
        with pytest.raises(store.HumanAuthorityError):
            raise store.PersonAuthorityError("x")

    def test_ops_alias(self) -> None:
        assert models.HUMAN_AUTHORITY_OPS is models.PERSON_AUTHORITY_OPS

    def test_config_alias(self) -> None:
        from helpers import make_test_config

        cfg = make_test_config(person_only_statuses=["deleted"])
        assert cfg.human_only_statuses == ["deleted"]


def _role_literal_comparisons(tree: ast.AST) -> list[int]:
    """Lines comparing anything to the literal ``"human"`` or ``"agent"``."""
    hits = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        if any(
            isinstance(o, ast.Constant) and o.value in ("human", "agent")
            for o in operands
        ):
            hits.append(node.lineno)
    return hits


def test_no_module_compares_the_stored_role_spelling_itself() -> None:
    """Every role test goes through ``is_person`` (models.py holds the one
    comparison, and ``role_label``), so no check can read a missing or odd
    ``by`` differently from another."""
    offenders = {}
    for path in sorted(_SRC.glob("*.py")):
        hits = _role_literal_comparisons(ast.parse(path.read_text()))
        if path.name == "models.py":
            # is_person and role_label: the two sanctioned comparisons
            # (role_label also compares to AGENT by name, not by literal).
            assert len(hits) <= 1, hits
            continue
        if hits:
            offenders[path.name] = hits
    assert offenders == {}


def test_the_scan_finds_a_comparison() -> None:
    tree = ast.parse('if by == "agent":\n    pass\nx = "human" != y\n')
    assert _role_literal_comparisons(tree) == [1, 3]
