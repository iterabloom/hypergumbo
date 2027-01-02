# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rot-guard: CODEOWNERS mirrors AGENTS.md's governance surface (GitHub syntax).

AGENTS.md §Governance Files is the authoritative list of paths whose changes
require the owner's (@josh-iterabloom) approval and which the agent must not self-merge. The
root ``CODEOWNERS`` file is the forge-enforced mirror of that list. These two
must not drift: adding a governance file to AGENTS.md without adding it to
CODEOWNERS silently drops it from the review gate.

Three assertions lock the contract:

  1. every path AGENTS.md names as governance is covered by a CODEOWNERS entry,
     and every CODEOWNERS entry with an owner is named there;
  2. every CODEOWNERS entry designates at least one ``@owner``, except the
     tracker's ops directories (auto-sync merges them without review; signed
     ops, ADR-0066, protect them once signing is enabled) and the playbooks,
     which the owner leaves without an owner on purpose; those entries
     must come after ``/.agent/`` because GitHub applies the last match;
  3. the patterns are GitHub gitignore-globs, not Forgejo/Gitea regex — this
     file was migrated from regex (``\\.githooks/.*``) to GitHub glob
     (``/.githooks/``) during the Codeberg → GitHub migration (PR-E), and must
     not regress to regex tells (``\\.`` escapes / ``.*`` quantifiers), which
     GitHub would misinterpret.

Pure file reads; no source import, so it neither contributes nor consumes
package coverage.
"""

# covers: CODEOWNERS, AGENTS.md

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
AGENTS_MD = REPO_ROOT / "AGENTS.md"
CODEOWNERS = REPO_ROOT / "CODEOWNERS"


def _norm(token: str) -> str:
    """Reduce an AGENTS.md path or a CODEOWNERS pattern to a comparable stem.

    Strips markdown backticks, leading/trailing ``/``, and the ``/**`` recursion
    suffix so ``.githooks/**`` (AGENTS.md) and ``/.githooks/`` (CODEOWNERS)
    normalize to the same ``.githooks``.
    """
    return token.strip().strip("`").strip("/").replace("/**", "").rstrip("/")


def _governance_paths() -> set[str]:
    line = next(
        ln
        for ln in AGENTS_MD.read_text().splitlines()
        if ln.lstrip().startswith("- **Governance Files:**")
    )
    return {_norm(t) for t in re.findall(r"`([^`]+)`", line)}


def _codeowners_entries() -> list[tuple[str, list[str]]]:
    entries: list[tuple[str, list[str]]] = []
    for raw in CODEOWNERS.read_text().splitlines():
        ln = raw.strip()
        if not ln or ln.startswith("#"):
            continue
        parts = ln.split()
        entries.append((parts[0], parts[1:]))
    return entries


def test_codeowners_covers_agents_governance_list() -> None:
    gov = _governance_paths()
    assert gov, "no governance paths parsed from AGENTS.md — parser drifted"
    owned = {_norm(p) for p, _ in _codeowners_entries()}
    missing = gov - owned
    assert not missing, (
        f"CODEOWNERS does not cover governance paths from AGENTS.md: "
        f"{sorted(missing)}"
    )


def test_agents_governance_list_names_everything_codeowners_gives_an_owner() -> None:
    """The other direction: a file held for the owner that the written rule leaves out is
    one an agent changes in good faith and has held."""
    held = {_norm(p) for p, owners in _codeowners_entries() if owners}
    unnamed = held - _governance_paths()
    assert not unnamed, f"AGENTS.md's governance list does not name: {sorted(unnamed)}"


#: Owner-less on purpose: tracker auto-sync PRs touch only the ops, and a
#: required code-owner review would hold every one of them for the owner;
#: a playbook changes without the owner's review.
OWNERLESS = ("/.agent/tracker/.ops/", "/.agent/tracker-workspace/.ops/",
             "/.agent/agent_playbooks_protocols_sops_skills/")

#: The owner's account with a seat on the repository. GitHub ignores an
#: owner without write access, which would leave the gate empty.
OWNER = "@josh-iterabloom"


def test_every_codeowners_entry_has_an_owner() -> None:
    for pattern, owners in _codeowners_entries():
        if pattern in OWNERLESS:
            continue
        assert owners, f"CODEOWNERS entry {pattern!r} designates no owner"
        assert all(o.startswith("@") for o in owners), (pattern, owners)


def test_only_the_tracker_ops_and_the_playbooks_are_ownerless() -> None:
    entries = _codeowners_entries()
    ownerless = [p for p, owners in entries if not owners]
    assert sorted(ownerless) == sorted(OWNERLESS)
    order = [p for p, _ in entries]
    for path in OWNERLESS:
        assert order.index(path) > order.index("/.agent/"), (
            f"{path} must follow /.agent/: GitHub applies the last match"
        )


def test_every_owner_is_the_seated_account() -> None:
    owners = {o for _, os_ in _codeowners_entries() for o in os_}
    assert owners == {OWNER}


def test_ci_definitions_are_owned() -> None:
    owned = {p for p, owners in _codeowners_entries() if owners}
    assert {"/.woodpecker/", "/.github/workflows/"} <= owned


def test_the_merge_gate_and_the_signing_code_are_owned() -> None:
    """Each entry names a file that exists: a renamed one would leave the gate unseen."""
    owned = {p for p, owners in _codeowners_entries() if owners}
    tracker = "/packages/hypergumbo-tracker/src/hypergumbo_tracker"
    signing = [f"{tracker}/{name}.py" for name in ("authority", "protected_config", "signing", "keys")]
    for path in ("/scripts/scheduled-gate", *signing):
        assert path in owned, path
        assert (REPO_ROOT / path.lstrip("/")).is_file(), path


def test_codeowners_uses_github_glob_not_forgejo_regex() -> None:
    for pattern, _ in _codeowners_entries():
        assert ".*" not in pattern, f"regex quantifier in CODEOWNERS: {pattern!r}"
        assert "\\" not in pattern, f"regex escape in CODEOWNERS: {pattern!r}"
