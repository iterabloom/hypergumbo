#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Session-start cadence check for the Fundamental Concept Audit and the
archaeology detect-and-distill round.

Two periodic owner-triggered jobs share one mechanism, each with its own
record (``CADENCES``): the concept audit (``.agent/.last_concept_audit.json``,
config section ``concept_audit``) and the archaeology round
(``.agent/.last_archaeology_round.json``, config section ``archaeology``).
Separate records because the two are run at different times: recording
one must not silence the other. Each reminder is a separate item in the
session-start message (``join_reminders``).

For each, reads its state file to find the SHA + timestamp
of the most recent recorded audit. Counts development commits between
that SHA and HEAD (excluding tracker auto-syncs). If the count exceeds
the threshold (default 72, configurable in ``.agent/tracker/config.yaml``
under ``concept_audit.commit_threshold``), prints a soft reminder that
the session-start hook will inject into the agent's context.

Soft prompt only: the hook reminds the agent to *surface* the audit to
the human, who picks the next suspect domain. The audit playbook flags
"running an audit while you're mid-feature" as an anti-pattern, so when
the working tree has uncommitted changes the message defers to the
next clean-tree session.

Threshold derivation: median ADR-to-ADR cadence is ≈ 4.5 calendar days;
the audit cadence target is ≈ 2× that; empirical commits/calendar-day
≈ 22 → ≈ 66 commits per 3 days, rounded up to 72 for a small margin.

Audits are recorded by ``scripts/concept-audit-record <suspect-domain>``
which updates the state file with the current HEAD SHA, ISO timestamp,
and suspect name; an archaeology round by
``scripts/concept-audit-record --archaeology <round>``. The archaeology
threshold defaults to the concept audit's: history accumulates in
comments with commit volume, which is what the count measures.

Failure modes are silent: a missing state file, missing config, GC'd
SHA, or git unavailable all return without output. The cadence hook is
a calibration nudge, not a hard gate, so swallowing errors is the right
default.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

# Discover repo root: this file lives at .agent/hooks/_shared/.
REPO_ROOT = Path(__file__).resolve().parents[3]
STATE_FILE = REPO_ROOT / ".agent" / ".last_concept_audit.json"
TRACKER_CONFIG = REPO_ROOT / ".agent" / "tracker" / "config.yaml"
DEFAULT_THRESHOLD = 72


def load_threshold(
    config_path: Path = TRACKER_CONFIG, section: str = "concept_audit",
) -> int:
    """Read the cadence threshold of ``section`` from ``config_path``.

    Returns ``DEFAULT_THRESHOLD`` if the file is missing, yaml is
    unavailable, or the key is absent — the cadence hook is a soft
    nudge, so missing config means "use the default" rather than
    "fail."
    """
    if not config_path.exists():
        return DEFAULT_THRESHOLD
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:  # pragma: no cover — yaml is a tracker dep
        return DEFAULT_THRESHOLD
    try:
        config = yaml.safe_load(config_path.read_text()) or {}
        if not isinstance(config, dict):
            return DEFAULT_THRESHOLD
        node = config.get(section) or {}
        if not isinstance(node, dict):
            return DEFAULT_THRESHOLD
        return int(node.get("commit_threshold", DEFAULT_THRESHOLD))
    except (OSError, ValueError, TypeError, AttributeError):
        return DEFAULT_THRESHOLD


def load_state(state_path: Path = STATE_FILE) -> dict | None:
    """Load the last-audit state, or ``None`` if absent or corrupt."""
    if not state_path.exists():
        return None
    try:
        return json.loads(state_path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def commits_since(sha: str, repo_root: Path = REPO_ROOT) -> int:
    """Count commits ``sha..HEAD``, excluding tracker auto-sync paths.

    Returns ``-1`` on git error (sha GC'd, repo not initialised, etc.)
    so the caller can distinguish "no commits since" (return 0) from
    "could not compute" (return -1).
    """
    try:
        result = subprocess.run(
            [
                "git", "rev-list", "--count", f"{sha}..HEAD",
                "--",
                ":(exclude).agent/tracker/.ops",
                ":(exclude).agent/tracker-workspace/.ops",
                ":(top)",
            ],
            cwd=str(repo_root),
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return -1
    if result.returncode != 0:
        return -1
    try:
        return int(result.stdout.strip())
    except ValueError:
        return -1


def has_dirty_tree(repo_root: Path = REPO_ROOT) -> bool:
    """Return True if the working tree has uncommitted non-auto-sync changes."""
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(repo_root),
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0:
        return False
    for line in result.stdout.splitlines():
        # status fields are 2 chars + 1 space + path
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if path.startswith(".agent/tracker/.ops"):
            continue
        if path.startswith(".agent/tracker-workspace/.ops"):
            continue
        if path:
            return True
    return False


def build_message(
    *, commits: int, threshold: int, suspect: str, last_date: str, dirty: bool,
) -> str:
    """Build the human-readable cadence reminder."""
    suspect_str = suspect or "an unrecorded domain"
    date_str = last_date or "an unknown date"
    header = (
        f"[Fundamental Concept Audit — cadence reminder]\n\n"
        f"It has been {commits} commits since the last conceptual audit "
        f"({suspect_str} on {date_str}). Threshold: {threshold}."
    )
    if dirty:
        body = (
            "\n\nWorking tree has uncommitted changes. The playbook flags "
            "running an audit mid-feature as an anti-pattern; defer this "
            "until the tree is clean and surface the reminder then."
        )
    else:
        body = (
            "\n\nSurface this to the user: ask whether to run a "
            "fundamental concept audit now and which suspect domain to "
            "pick. The playbook lives at "
            ".agent/agent_playbooks_protocols_sops_skills/"
            "what-if-we-dont-know-what-the-fuck-we-are-talking-about-"
            "audit-aka-fundamental-concept-audit.md. Record completion "
            "with: scripts/concept-audit-record <suspect-domain>"
        )
    return header + body


class Cadence(NamedTuple):
    """One periodic job the session-start hook reminds the owner of.

    ``label_key`` names the state-file field holding what the last run was
    about (the concept audit's suspect domain, the archaeology round's
    name); the other fields (``last_audit_sha``, ``last_audit_iso_date``,
    ``audits_run``) are shared, so one loader and one recorder serve both.
    A ``NamedTuple``, not a dataclass: the tests load this file without
    registering it in ``sys.modules``, which ``dataclass`` needs.
    """

    state_file: Path
    config_section: str
    label_key: str


CONCEPT_AUDIT = Cadence(
    state_file=STATE_FILE, config_section="concept_audit",
    label_key="suspect_domain",
)
ARCHAEOLOGY = Cadence(
    state_file=REPO_ROOT / ".agent" / ".last_archaeology_round.json",
    config_section="archaeology", label_key="round",
)
CADENCES = (CONCEPT_AUDIT, ARCHAEOLOGY)

ARCHAEOLOGY_PLAYBOOK = (
    ".agent/agent_playbooks_protocols_sops_skills/"
    "archaeology-detect-and-distill-playbook.md"
)


def build_archaeology_message(
    *, commits: int, threshold: int, round_name: str, last_date: str,
    dirty: bool,
) -> str:
    """Build the archaeology-round reminder (same shape as ``build_message``)."""
    header = (
        "[Archaeology detect-and-distill — cadence reminder]\n\n"
        f"It has been {commits} commits since the last archaeology round "
        f"({round_name or 'an unrecorded round'} on "
        f"{last_date or 'an unknown date'}). Threshold: {threshold}."
    )
    if dirty:
        return header + (
            "\n\nWorking tree has uncommitted changes. A round edits "
            "comments across many files from one clean branch (the "
            "playbook's Phase 0); defer this until the tree is clean and "
            "surface the reminder then."
        )
    return header + (
        "\n\nSurface this to the user: ask whether to run an archaeology "
        "round now (the owner chooses the tiers). The playbook lives at "
        f"{ARCHAEOLOGY_PLAYBOOK}. Record completion with: "
        "scripts/concept-audit-record --archaeology <round>"
    )


def reminder(
    cadence: Cadence,
    *,
    state_path: Path | None = None,
    config_path: Path = TRACKER_CONFIG,
    repo_root: Path = REPO_ROOT,
) -> str | None:
    """Return ``cadence``'s reminder, or ``None`` when it is not due.

    Silent (``None``) when there is no record, no SHA, the commit count
    cannot be computed, or the count is under the threshold.
    """
    state = load_state(state_path or cadence.state_file)
    if state is None:
        return None
    last_sha = state.get("last_audit_sha") or ""
    if not last_sha:
        return None
    n = commits_since(last_sha, repo_root)
    if n < 0:
        return None
    threshold = load_threshold(config_path, cadence.config_section)
    if n < threshold:
        return None
    label = state.get(cadence.label_key, "")
    last_date = state.get("last_audit_iso_date", "")
    dirty = has_dirty_tree(repo_root)
    if cadence is ARCHAEOLOGY:
        return build_archaeology_message(
            commits=n, threshold=threshold, round_name=label,
            last_date=last_date, dirty=dirty,
        )
    return build_message(
        commits=n, threshold=threshold, suspect=label, last_date=last_date,
        dirty=dirty,
    )


def join_reminders(messages: list[str]) -> str:
    """Join reminders so each stays its own item in the session-start text.

    The separator is the one ``session_start_logic.sh`` puts between the
    mode prompt and this script's output, for the same reason: an agent
    that handles the first item must not read the second as handled.
    """
    return (
        "\n\nALSO REQUIRED (separate item — do not treat as resolved by "
        "handling the prompt above): "
    ).join(messages)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover
    _ = argv  # not parsed; kept for parity with other hook scripts
    messages = [m for c in CADENCES if (m := reminder(c)) is not None]
    if messages:
        print(join_reminders(messages))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv))
