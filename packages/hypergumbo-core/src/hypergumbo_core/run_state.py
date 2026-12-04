# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a test run ran against: the tree by content, and the environment.

A run record says which tests ran and which failed. To reuse that later (does
this pass still hold? did this failure follow that change?) a reader has to
know whether two runs saw the same inputs, and a commit sha does not say: runs
are made on uncommitted work, an edit is committed unchanged, an edit is taken
back.

THE STATE OF A TREE IS ITS CONTENT. :class:`TreeState` is a commit plus, for
every path that differs from it (tracked or not), a token for what the path
holds: ``"<mode> <blob>"`` as ``git ls-tree`` spells the two, or ``None`` for
a path that is gone. The mode is part of the token because a test can depend
on it (a script that must be executable). :func:`state_id` names a state by
that content, so the same tree reached by another route has the same name.

THE ENVIRONMENT IS PART OF THE INPUTS. :func:`environment_id` names the Python
version and the installed distributions; a run under another interpreter or
another set of packages answered a different question.

Nothing here runs git or reads the environment: ``scripts/coverage-select
run-begin`` gathers the tokens and the versions when a run starts, so every
rule is a pure function of its arguments.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Optional


@dataclass(frozen=True)
class TreeState:
    """A tree by content: ``head`` and, for each path that differs from it, the
    ``"<mode> <blob>"`` it holds (``None``: the path is gone)."""

    head: str
    differing: Mapping[str, Optional[str]] = field(default_factory=dict)


def state_id(state: TreeState) -> str:
    """A digest naming ``state``: equal for equal content at one commit."""
    body = json.dumps([state.head, sorted(state.differing.items())])
    return hashlib.sha256(body.encode()).hexdigest()


def environment_id(python: str, distributions: Iterable[tuple[str, str]]) -> str:
    """A digest of the Python version and the installed distributions.

    Names are compared as packaging normalises them (case, ``-``, ``_`` and
    ``.`` are one), since one distribution is listed under either spelling.
    """
    installed = sorted(
        (re.sub(r"[-_.]+", "-", name).lower(), version)
        for name, version in distributions
    )
    return hashlib.sha256(json.dumps([python, installed]).encode()).hexdigest()
