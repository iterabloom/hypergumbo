# SPDX-License-Identifier: MPL-2.0
"""Idempotent setup wizard for the hypergumbo tracker.

Runs a sequence of checks that inspect the tracker's operational state,
auto-fix what can be fixed, and report advisory diagnostics for the rest.
Auto-fix covers directory creation, gitattributes (both the tracker-local
and repo-root files), .gitignore entries, config.yaml.template creation,
config copy, config ownership and permissions, group
permissions, ``core.sharedRepository``, the textconv driver,
``safe.directory``, the wrapper shims (when the config's
``setup.create_wrapper_scripts`` asks for them), the managed AGENTS.md block,
``core.hooksPath``, and the journal-recovery git hooks (when the config's
``setup.install_recovery_hooks`` asks for them).

Each check returns a CheckResult with status ok/fixed/warn/error. The wizard
is idempotent: running it twice with no changes between runs produces no
"fixed" result on the second run (advisory warnings, such as the
host-protected-config opt-in, persist until a human acts on them). Two checks
that disagree about one file cannot converge — e.g. check #10b setting
config.yaml to 0444 while check #12's group sweep puts group-write back, both
reporting "fixed" on every run — so ``_MODE_MANAGED_FILENAMES`` arbitrates
which check owns a file's mode.

**Generated text follows the loaded config.** The managed AGENTS.md block and
the ``--with-policy-template`` status table name only statuses the config the
tracker loads offers (:func:`render_managed_block_content`,
:func:`render_policy_template`); a status a kind deprecates is left out.
``run_setup`` loads that config after the core checks (which create it in a
fresh repository) and falls back to the built-in defaults when it cannot be
loaded. ``MANAGED_BLOCK_CONTENT`` / ``_POLICY_TEMPLATE`` are the renderings for
the built-in defaults.

**Host-protected deployments.** When ``/etc/hypergumbo-tracker`` is in force
the in-repo ``config.yaml`` is ignored by the loader entirely. Every check that
reads, validates or reports on config MUST resolve it through
:func:`authoritative_config`; otherwise the wizard inspects and edits a decoy,
which is a worse failure than no wizard because it looks like it worked.

The check sequence covers four areas:
1. **Core infrastructure** (checks 1-15): directory structure, git plumbing,
   config validation, ownership, home traversability, group permissions,
   textconv driver, data integrity.
2. **Agentic infrastructure** (checks 16-21): wrapper scripts, agent
   instructions, hook integration, whether journal-recovery hooks exist
   (written into the git directory only on the config's opt-in, never over
   a hook setup did not write), autonomous mode consistency, reflection
   state validity. NOT read-only — the wrapper-shim, AGENTS.md-block,
   ``core.hooksPath`` and recovery-hook checks all write to the repo and
   return ``status="fixed"``.
3. **Sync prerequisites** (check 22): the sync remote, the token sync needs
   for its forge (the config's ``sync.github_token_env`` names a GitHub
   token's variables),
   git identity — advisory check for ``htrac sync`` workflow.
4. **Install provenance** (check 23): who can modify the running tracker
   code. Advisory, and an accident guard rather than a security control —
   it lives inside the artifact it audits (see the function docstring).

Entry point: ``run_setup(root, repo_root, *, with_policy_template=False)``
returns a list of CheckResult; the keyword drives policy-template scaffolding.
``format_results`` and ``results_to_json`` (both in this module) render them;
the ``setup`` handler in cli.py prints the result. ``generate_human_shim(root)``
returns a copy-paste command block for the human, which that handler prints
when the agent declines to continue. ``config_lock`` / ``config_unlock`` (0444 / 0644; they raise
``OwnershipTransferRefused`` internally and swallow it) are shared with
configure.py, migration.py and cli.py.
"""

from __future__ import annotations

import datetime
import grp
import json
import os
import pwd
import re
import shlex
import shutil
import sys
import tempfile
import subprocess  # nosec B404
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from hypergumbo_tracker import git_hooks, user_state
from hypergumbo_tracker.authority import agent_patterns_for, is_person, resolve_actor
from hypergumbo_tracker.models import (
    _DEFAULT_CONFIG_RAW,
    ConfigValidationError,
    TrackerConfig,
    _parse_config_dict,
)
from hypergumbo_tracker.store import _find_git_dir
from hypergumbo_tracker.sync import (
    _git,
    _load_env,
    api_base_from_url,
    forge_backend,
    forge_token,
    missing_forge_token_message,
    no_forge_token_message,
    shows_push_refs,
)
from hypergumbo_tracker.validation import ValidationResult, validate_all


# ---------------------------------------------------------------------------
# Config file permission helpers
# ---------------------------------------------------------------------------


class OwnershipTransferRefused(PermissionError):
    """Raised when the chmod fallback would hand a governance file to an agent."""


def _config_chmod_fallback(path: Path, mode: int) -> None:
    """Copy-then-atomic-rename fallback when chmod fails (cross-user).

    **REFUSES WHEN THE CALLER IS AN AGENT (INV-mizid).** This fallback exists so
    the HUMAN can reclaim a config the agent owns, and it works by writing a new
    file — which the caller then owns. Run in the other direction it silently
    transfers the governance config TO the agent: any agent-run caller of
    ``config_lock`` on an existing human-owned config (``chmod`` raises
    PermissionError for the non-owner) would "fix" it by making the agent the
    owner. The guard lives here rather than at each call site so every caller
    inherits it.

    When the current user doesn't own config.yaml (e.g. human user vs agent
    user), path.chmod() raises PermissionError. This fallback writes a copy
    to a tempfile in the SAME directory as the target, then ``os.rename``s it
    over the target atomically, and chmods the new file (now owned by the
    current user).

    Same-directory tempfile + atomic rename is load-bearing, not incidental.
    A tempfile in ``/tmp`` (``mkstemp()``'s default) moved with
    ``shutil.move`` degrades to a cross-filesystem ``copy2 + unlink`` when
    ``/tmp`` is a separate tmpfs, exposing a window where the target dentry is
    briefly absent or carries a umask-respecting (not 0o644/0o444) mode before
    ``copystat`` normalises it; readers of ``config.yaml`` during
    ``config_lock`` / ``config_unlock`` flips can race that window.
    ``store.py::_take_ownership_via_tmp`` uses the same pattern for the same
    reason.
    """
    # ``path`` is ``.agent/tracker/config.yaml`` or
    # ``.agent/tracker-workspace/config.yaml`` (config_lock's callers); either
    # way the patterns are the tracker's, from the file the loader reads.
    by, username = resolve_actor(agent_patterns_for(path.parent.parent / "tracker"))
    if not is_person(by):
        raise OwnershipTransferRefused(
            f"refusing to rewrite {path} as agent user {username!r}: the "
            f"copy-and-rename fallback would transfer ownership of the "
            f"governance config to the agent (INV-mizid)"
        )

    fd, tmp_str = tempfile.mkstemp(
        suffix=".yaml", prefix=".htrac_config_", dir=str(path.parent),
    )
    tmp = Path(tmp_str)
    try:
        os.close(fd)
        shutil.copy2(path, tmp)
        os.rename(tmp, path)
        path.chmod(mode)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def config_unlock(path: Path) -> None:
    """Temporarily make config.yaml writable (for human writes).

    An agent that cannot change the mode is the CORRECT outcome, not an error,
    so the refusal is reported and swallowed rather than raised: the file simply
    keeps the permissions it had.
    """
    if path.exists():
        try:
            path.chmod(0o644)
        except OSError:
            try:
                _config_chmod_fallback(path, 0o644)
            except OwnershipTransferRefused as exc:
                print(f"warning: {exc}", file=sys.stderr)


def config_lock(path: Path) -> None:
    """Set config.yaml read-only (0444).

    See :func:`config_unlock` on why an agent's refusal is swallowed.
    """
    if path.exists():
        try:
            path.chmod(0o444)
        except OSError:
            try:
                _config_chmod_fallback(path, 0o444)
            except OwnershipTransferRefused as exc:
                print(f"warning: {exc}", file=sys.stderr)


def authoritative_config(
    root: Path, repo_root: Path | None
) -> tuple[Path, bool]:
    """The config ``load_config`` will ACTUALLY read, and whether it is protected.

    Every check that reads, validates, edits or reports on ``config.yaml`` must
    resolve it through here. Once the host opts into ``/etc/hypergumbo-tracker``
    the in-repo file is ignored ENTIRELY — not merged, not a fallback — so a
    wizard that kept editing ``.agent/tracker/config.yaml`` would let a human
    make governance changes that silently do nothing, and would validate a file
    with no bearing on what the tracker enforces. That is a worse failure than
    having no host protection at all, because it looks like it worked.

    Returns ``(path, protected)``. When protection is on but this repo has no
    config under the host root, the returned path is the one it SHOULD live at
    — callers report it as missing rather than silently reverting to the in-repo
    file. Check 10c owns the remediation text for that case.
    """
    from hypergumbo_tracker import protected_config as pc

    in_repo = root / "tracker" / "config.yaml"
    if repo_root is None or not pc.protection_enabled():
        return in_repo, False
    try:
        found = pc.find_protected_config(repo_root)
    except pc.ProtectedConfigError:
        # Ambiguous (two directories claim one hash). Check 10c reports it;
        # here we only need to say "protected, and not usable".
        found = None
    if found is not None:
        return found, True
    return pc.PROTECTED_ROOT / pc.legible_repo_id(repo_root) / "config.yaml", True


@dataclass
class CheckResult:
    """Result of a single setup check.

    Attributes:
        name: Machine-readable check identifier (e.g. "directory_structure").
        status: One of "ok", "fixed", "warn", "error".
        message: Human-readable one-line summary.
        details: Additional lines (fix instructions, context).
    """

    name: str
    status: str
    message: str
    details: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Tracker concept definitions for AGENTS.md scanning (check #17)
# ---------------------------------------------------------------------------

#: Optional keys of a concept: ``requires_status`` (asked for only when the
#: config offers that status) and ``engineering_rule`` (asked for only when
#: ``setup.check_engineering_rules`` is on).

TRACKER_CONCEPTS: dict[str, dict[str, Any]] = {
    "context_protection": {
        "description": "Agents should use CLI (not read .ops files directly)",
        "patterns": [
            r"tracker\s+show",
            r"\.ops\b.*(?:pollute|context|don't read|refuse)",
            r"show\s+<ID>",
        ],
        "suggestion": (
            "Add to your agent instructions:\n"
            "  Always use `htrac show <ID>` to read tracker item state.\n"
            "  Never read .ops files directly — they are internal operation logs\n"
            "  that will pollute your context window."
        ),
    },
    "task_selection": {
        "description": "Agents should use `ready` for task selection",
        "patterns": [
            r"tracker\s+ready",
            r"htrac\s+ready",
        ],
        "suggestion": (
            "Add to your agent instructions:\n"
            "  Use `htrac ready` (not `list`) to pick your next work item.\n"
            "  `ready` filters to actionable items sorted by priority."
        ),
    },
    "commit_convention": {
        "description": "Tracker-only changes use tracker: commit prefix",
        "patterns": [
            r"tracker:\s",
            r"commit.*prefix.*tracker",
        ],
        "suggestion": (
            "Add to your agent instructions:\n"
            "  Tracker-only changes use a `tracker:` conventional-commit prefix."
        ),
    },
    "structural_fix_protocol": {
        "engineering_rule": True,
        "description": (
            "Assume a bug is a symptom of a deeper issue affecting multiple "
            "disparate parts of the codebase"
        ),
        "patterns": [
            r"assume\s+structural",
            r"name\s+the\s+invariant",
            r"scope\s+expansion",
        ],
        "suggestion": (
            "Add to your agent instructions:\n"
            "  When fixing a bug, assume it is a symptom of a deeper issue\n"
            "  affecting multiple parts of the codebase. Name the violated\n"
            "  invariant, then check for analogous issues via scope expansion."
        ),
    },
    "tdd_protocol": {
        "engineering_rule": True,
        "description": "Agents should follow TDD (Red/Green/Refactor)",
        "patterns": [
            r"red.*green.*refactor",
            r"failing\s+test\s+first",
            r"write.*test.*before",
        ],
        "suggestion": (
            "Add to your agent instructions:\n"
            "  Follow TDD: write a failing test first (Red), make it pass\n"
            "  (Green), then refactor. Do not skip the refactor phase."
        ),
    },
    "coverage_requirement": {
        "engineering_rule": True,
        "description": "Test coverage target should be explicit",
        "patterns": [
            r"100%.*coverage",
            r"cov-fail-under",
            r"coverage.*100",
        ],
        "suggestion": (
            "Add to your agent instructions:\n"
            "  Maintain 100% test coverage. Verify with:\n"
            "    pytest --cov-fail-under=100"
        ),
    },
    "batching": {
        "description": "Tracker operations should be batched into fewer commits",
        "patterns": [
            r"batch.*tracker",
            r"tracker.*batch",
            r"fewer\s+commits.*tracker",
        ],
        "suggestion": (
            "Add to your agent instructions:\n"
            "  Batch tracker operations into fewer commits rather than committing\n"
            "  after every `htrac update` call."
        ),
    },
    "human_review_status": {
        "requires_status": "needs_human_review",
        "description": "Agents should know about needs_human_review, the status for a person's review",
        "patterns": [
            r"needs_human_review",
        ],
        # ``{stopping}`` is filled from the config (:func:`concept_suggestion`).
        "suggestion": (
            "Add to your agent instructions:\n"
            "  Use `needs_human_review` status for governance proposals, architectural\n"
            "  questions, or anything requiring a person's judgment. This status {stopping}\n"
            "  — a person triages these items in the TUI."
        ),
    },
}


def concept_suggestion(name: str, config: TrackerConfig) -> str:
    """The text ``htrac setup`` suggests for the missing concept ``name``.

    Fixed text, except where it states what the config decides: whether
    ``needs_human_review`` blocks stopping is whether
    ``stop_hook.blocking_statuses`` lists it.
    """
    suggestion: str = TRACKER_CONCEPTS[name]["suggestion"]
    if name != "human_review_status":
        return suggestion
    stopping = (
        "BLOCKS stopping (stop_hook.blocking_statuses lists it)"
        if "needs_human_review" in config.blocking_statuses
        else "does NOT block stopping"
    )
    return suggestion.format(stopping=stopping)

# ---------------------------------------------------------------------------
# Managed AGENTS.md block — injected/updated by _check_agents_md
# ---------------------------------------------------------------------------

MANAGED_BLOCK_BEGIN = (
    "<!-- BEGIN tracker-governance "
    "(managed by htrac setup — edits may be overwritten) -->"
)
MANAGED_BLOCK_END = "<!-- END tracker-governance -->"

def _offered_statuses(config: TrackerConfig) -> list[str]:
    """The statuses the generated text may recommend, in config order.

    A status some kind lists in ``deprecated_statuses`` is left out: the
    tracker still reads it from old ops, but rejects it on new writes for that
    kind, so recommending it sends an agent into a refusal.
    """
    deprecated = {
        s
        for kind in config.kinds.values()
        for s in (kind.deprecated_statuses or [])
    }
    return [s for s in config.statuses if s not in deprecated]


def _agent_resolutions(config: TrackerConfig) -> list[str]:
    """Resolved statuses an agent may set: offered, and not reserved to a person."""
    offered = set(_offered_statuses(config))
    return [
        s for s in config.resolved_statuses
        if s in offered and s not in config.person_only_statuses
    ]


def _resolution_example(config: TrackerConfig) -> tuple[str, str] | None:
    """(example item ID, status) for the block's "resolve an item" commands.

    The first kind, in config order, that allows one of the resolved statuses
    an agent may set, with the first such status: an example the tracker
    accepts (``update`` refuses a status the item's kind does not allow).
    None when no kind allows any.
    """
    resolutions = _agent_resolutions(config)
    for kind in config.kinds.values():
        for status in resolutions:
            if kind.allowed_statuses is None or status in kind.allowed_statuses:
                return f"{kind.prefix}-foo", status
    return None


def render_managed_block_content(config: TrackerConfig) -> str:
    """The managed AGENTS.md block for ``config``.

    The text is written into an adopting repository and agents act on it, so
    every status and kind it names comes from the config the tracker loads:
    the resolution example is an item of a configured kind set to a resolved
    status that kind allows (:func:`_resolution_example`), the Quick Reference
    creates the configured kinds, and the ``needs_human_review`` paragraph
    appears only when that status exists. A config where no kind allows a
    resolved status an agent may set gets no resolution paragraph and no
    "Resolve item" row, rather than an example the tracker would reject.
    """
    resolutions = _agent_resolutions(config)
    offered = _offered_statuses(config)
    example = _resolution_example(config)
    closing = f"close {example[0]}, " if example else ""
    parts = [
        """\
### Tracker (Tool Usage)

The project uses [htrac](https://pypi.org/project/hypergumbo-tracker/), a \
YAML-backed structured tracker. These rules govern correct tool usage in any \
repo that adopts the tracker.

**Agent Context Protection:** Always use `htrac show <ID>` or \
`htrac --json show <ID>` to read tracker item state. `--json` is a \
GLOBAL flag and goes BEFORE the subcommand; the trailing form exits 2 with a \
usage error on stderr and empty stdout, which a JSON consumer misreads as a \
missing item. Always refuse \
to read files ending in `.ops`. These are internal operation logs that will \
pollute your context window with historical data you don't need. The CLI \
compiles ops into current state — that's what you want.

**Auto-Sync:** NEVER manually commit or push tracker `.ops` files. The \
tracker has a built-in auto-sync mechanism that automatically creates \
branches, commits, pushes, polls CI, and merges when pending ops exceed the \
threshold. Do NOT include `.agent/tracker-workspace/.ops/` or \
`.agent/tracker/.ops/` in feature branch commits.

**Task Selection:** Use `htrac ready` (not `list`) to pick your \
next work item. `ready` filters to actionable items sorted by priority.

**Batching:** Batch tracker operations into fewer commits rather than \
committing after every `htrac update` call. Perform all tracker \
updates for a logical unit of work, then commit once with a summary message.

**Commit Convention:** Tracker-only changes use a `tracker:` \
conventional-commit prefix:
```
tracker: """
        + closing
        + """update 3 items
```
"""
    ]
    if example is not None:
        item_id, status = example
        named = ", ".join(f"`{s}`" for s in resolutions)
        parts.append(
            f"""
**Resolution Rationale:** When changing a tracker item to a resolved state \
({named}), always record WHY by following up with a \
discussion entry:
```bash
htrac update {item_id} --status {status}
htrac discuss {item_id} "Fixed in PR #1234. Root cause was X."
```
Alternatively, combine: `htrac update {item_id} --status {status} \
--note "Fixed in PR #1234."` (`--note` is shorthand for `discuss`). \
Omitting the rationale loses context about why work was completed or deferred.
"""
        )
    rows = [
        "| `htrac ready` | Pick next work item |",
        "| `htrac show <ID>` | Read item state |",
        *(
            f"| `htrac add --kind {kind} ...` | Create {kind.replace('_', ' ')} |"
            for kind in config.kinds
        ),
    ]
    if example is not None:
        rows.append(
            f"| `htrac update <ID> --status {example[1]} "
            f'--note "..."` | Resolve item |'
        )
    rows += [
        '| `htrac discuss <ID> "message"` | Add discussion |',
        "| `htrac check-messages` | Check unread messages |",
        "| `htrac count-todos` | Count blocking items |",
        "| `htrac batch <file>` | Batch operations |",
    ]
    parts.append(
        """
**Unread Messages:** Use `htrac check-messages` to see items \
with unread discussion messages from a person.

**Quick Reference:**
| Command | Purpose |
|---------|---------|
"""
        + "\n".join(rows)
        + "\n"
    )
    if "needs_human_review" in offered:
        parts.append(
            """
**`needs_human_review` status:** Use this for governance proposals, \
architectural questions, or anything requiring a person's judgment. Items \
with this status are visible in the TUI for a person to triage.
"""
        )
    parts.append(
        """
Configure which statuses block agent stopping, and what each status means \
for agent behavior, in your project's governance policy."""
    )
    return "".join(parts)


#: What a status asks of an agent, for the status names the built-in default
#: config and hypergumbo's own config define. A status not named here gets a
#: line from its category (:func:`_status_behaviour`), so a repository's own
#: statuses still get a row.
_STATUS_BEHAVIOUR: dict[str, str] = {
    "violated": "Investigate deeply; assume structural",
    "todo_hard": "Investigate deeply; assume structural",
    "todo_soft": "Resolve normally",
    "pending_validation": "Fix deployed; validate it",
    "in_progress": "Being worked on",
    "needs_human_review": "Do not work on; await a person's review",
    "satisfied": "Holds, with positive evidence",
    "done": "Resolved",
    "wont_do": "Decided against",
}


def _status_behaviour(config: TrackerConfig, status: str) -> str:
    """The "Agent behavior" cell of ``status``'s row in the policy table."""
    behaviour = _STATUS_BEHAVIOUR.get(status)
    if behaviour is None:
        if status in config.blocking_statuses:
            behaviour = "Work on it before stopping"
        elif status in config.resolved_statuses:
            behaviour = "Resolved"
        else:
            behaviour = "Not blocking"
    if status in config.person_only_statuses:
        behaviour += " (person only)"
    return behaviour


#: The decision-tree questions of the policy template, each with the statuses
#: that answer it, most specific first. A question none of whose statuses the
#: config offers is left out.
_DECISION_TREE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Is this a structural/invariant issue?", ("violated", "todo_hard")),
    ("Is this a normal backlog item?", ("todo_soft",)),
    ("Does this need a person's judgment?", ("needs_human_review",)),
)


def render_policy_template(config: TrackerConfig) -> str:
    """The project-owned status policy section scaffolded for ``config``.

    One table row per status the config offers (deprecated ones left out),
    with "Blocks stopping?" read from ``stop_hook.blocking_statuses``.
    """
    offered = _offered_statuses(config)
    lines = [
        "### Tracker Status Policy",
        "",
        "> **This section is yours** — `htrac setup` will never modify it. Customize",
        "> the status semantics, stopping behavior, and investigation depth for your",
        "> project.",
        "",
        "| Status | Blocks stopping? | Agent behavior |",
        "|--------|-----------------|----------------|",
    ]
    for status in offered:
        blocks = "Yes" if status in config.blocking_statuses else "No"
        lines.append(
            f"| `{status}` | {blocks} | {_status_behaviour(config, status)} |"
        )
    tree = []
    for question, candidates in _DECISION_TREE:
        present = [f"`{s}`" for s in candidates if s in offered]
        if present:
            tree.append(f"- {question} → {' or '.join(present)}")
    if tree:
        lines += ["", "**Decision tree for choosing a status:**", *tree]
    return "\n".join(lines) + "\n"


_BUILT_IN_CONFIG = _parse_config_dict(_DEFAULT_CONFIG_RAW)

#: The managed block and policy template for the built-in default config: what
#: a fresh repository gets. :func:`_check_agents_md` renders them for the
#: config actually loaded.
MANAGED_BLOCK_CONTENT = render_managed_block_content(_BUILT_IN_CONFIG)
_POLICY_TEMPLATE = render_policy_template(_BUILT_IN_CONFIG)


def _inject_managed_block(
    content: str,
    *,
    with_policy_template: bool = False,
    config: TrackerConfig | None = None,
) -> tuple[str, str]:
    """Inject or replace the managed tracker-governance block in AGENTS.md.

    ``config`` decides the statuses the block and the policy template name
    (None: the built-in defaults).

    Returns (new_content, action) where action is one of:
    - "injected" if the block was newly inserted
    - "updated" if existing block content was replaced
    - "" if the block already matches (no change needed)
    """
    if config is None:
        config = _BUILT_IN_CONFIG
    block = (
        f"{MANAGED_BLOCK_BEGIN}\n{render_managed_block_content(config)}\n"
        f"{MANAGED_BLOCK_END}"
    )

    begin_idx = content.find(MANAGED_BLOCK_BEGIN)
    end_idx = content.find(MANAGED_BLOCK_END)

    if begin_idx != -1 and end_idx != -1:
        # Replace existing block
        old_block = content[begin_idx : end_idx + len(MANAGED_BLOCK_END)]
        if old_block == block:
            return content, ""
        new_content = content[:begin_idx] + block + content[end_idx + len(MANAGED_BLOCK_END) :]
        return new_content, "updated"

    # No delimiters — find insertion point
    suffix = ""
    if with_policy_template:
        suffix = "\n\n" + render_policy_template(config)

    # Look for an existing ### Tracker or ## Tracker section
    tracker_heading = re.search(
        r"^(#{2,3})\s+Tracker\b.*$", content, re.MULTILINE,
    )
    if tracker_heading:
        # Insert after the heading line
        insert_pos = tracker_heading.end()
        new_content = (
            content[:insert_pos]
            + "\n\n"
            + block
            + suffix
            + content[insert_pos:]
        )
        return new_content, "injected"

    # No Tracker section — append at end
    if content and not content.endswith("\n"):
        content += "\n"
    new_content = content + "\n" + block + suffix + "\n"
    return new_content, "injected"


#: Probed in order by :func:`_detect_shared_group`, relative to ``.agent/``.
#: Most specific first — these are the directories a two-user setup actually
#: ``chgrp``s, and the ones whose group the check is trying to learn.
_SHARED_GROUP_PROBES = (
    "tracker",
    "tracker/.ops",
    "tracker-workspace",
    "tracker-workspace/.ops",
    "tracker-workspace/stealth",
)


#: Filenames whose mode is owned by the config checks (#10b), NOT by the
#: group-permission sweep (#12). Without this exclusion the two checks
#: contradict each other on every run: #10b sets config.yaml to 0444, then #12
#: sees a file "missing" g+rw and puts group-write back, landing on 0464. Both
#: then report "fixed" forever, so the wizard never converges — and 0464 in a
#: shared group means the agent can write whichever config it does not own,
#: which is the exact boundary #10b exists to hold.
_MODE_MANAGED_FILENAMES = frozenset({"config.yaml"})


def _detect_shared_group(root: Path) -> int | None:
    """Detect the shared group of a two-user setup, or None if single-user.

    Returns the gid of the first probed directory whose group is not the
    current user's primary group.

    **It probes the TRACKER directories first, not ``.agent/`` itself.**
    ``root`` here is ``.agent/`` (see :func:`run_setup`). ``.agent/`` and the
    repo toplevel are routinely left at the owning user's primary group even
    on a correctly configured two-user box, because the setup instructions
    ``chgrp`` the tracker directories and ``.git``, not the checkout. Probing
    only those two would report "single-user" on a genuine two-user
    deployment, and the callers that gate on it would silently do nothing.
    The one with teeth is :func:`_check_directory_structure`, which would then
    create any missing tracker directory WITHOUT the shared group or setgid
    bit — leaving a fresh ``.ops`` or ``stealth`` the other user cannot write.

    ``root`` / ``root.parent`` are still probed, last, as a fallback: a
    deployment that did ``chgrp`` the whole checkout is still two-user.
    """
    current_primary_gid = pwd.getpwuid(os.getuid()).pw_gid
    candidates = [root / rel for rel in _SHARED_GROUP_PROBES]
    candidates += [root, root.parent]
    for candidate in candidates:
        if candidate.exists():
            gid = candidate.stat().st_gid
            if gid != current_primary_gid:
                return gid
    return None


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------


def _check_git_repo(root: Path) -> tuple[CheckResult, Path | None]:
    """Check #1: Verify we're inside a git repository.

    Returns the check result and the repo root path (None if not in a repo).
    """
    git_dir = _find_git_dir(root)
    if git_dir is None:
        return (
            CheckResult(
                name="git_repo",
                status="warn",
                message="Not inside a git repository",
                details=[
                    "Lamport clocks, textconv, and git hooks won't work.",
                    "The tracker can still function without git.",
                ],
            ),
            None,
        )

    # Resolve repo root from .git dir
    if git_dir.is_file():
        # Worktree: .git is a file pointing elsewhere
        repo_root = git_dir.parent
    else:
        repo_root = git_dir.parent

    return (
        CheckResult(
            name="git_repo",
            status="ok",
            message="Git repository detected",
        ),
        repo_root,
    )


def _check_directory_structure(root: Path) -> CheckResult:
    """Check #2: Create required directory structure.

    Directories: .agent/, .agent/tracker/, .agent/tracker/.ops/,
    .agent/tracker-workspace/.ops/, .agent/tracker-workspace/stealth/.
    """
    dirs = [
        root,
        root / "tracker",
        root / "tracker" / ".ops",
        root / "tracker-workspace" / ".ops",
        root / "tracker-workspace" / "stealth",
    ]

    shared_gid = _detect_shared_group(root)

    created: list[str] = []
    existed: list[str] = []
    for d in dirs:
        if d.exists():
            existed.append(str(d))
        else:
            d.mkdir(parents=True, exist_ok=True)
            if shared_gid is not None:
                try:
                    os.chown(d, -1, shared_gid)
                    os.chmod(d, 0o2775)  # noqa: S103  # nosec B103 — intentional: setgid + group-write for two-user setup
                except OSError:
                    pass  # _check_group_permissions will catch this
            created.append(str(d))

    if created:
        return CheckResult(
            name="directory_structure",
            status="fixed",
            message=f"Created {len(created)} director{'y' if len(created) == 1 else 'ies'}",
            details=[f"  created: {p}" for p in created],
        )
    return CheckResult(
        name="directory_structure",
        status="ok",
        message="Directory structure",
    )


def _check_gitattributes(root: Path) -> CheckResult:
    """Check #3: Ensure .gitattributes in .ops/ dirs contain merge=union."""
    ops_dirs = [
        root / "tracker" / ".ops",
        root / "tracker-workspace" / ".ops",
    ]
    required_line = "*.ops merge=union"
    fixed: list[str] = []

    for ops_dir in ops_dirs:
        ga_path = ops_dir / ".gitattributes"
        if ga_path.exists():
            content = ga_path.read_text()
            if required_line not in content:
                # Append the missing line
                with open(ga_path, "a") as f:
                    if content and not content.endswith("\n"):
                        f.write("\n")
                    f.write(required_line + "\n")
                fixed.append(str(ops_dir))
        else:
            ga_path.write_text(required_line + "\n")
            fixed.append(str(ops_dir))

    if fixed:
        return CheckResult(
            name="gitattributes",
            status="fixed",
            message=(
                f".gitattributes — added '{required_line}' "
                f"to {len(fixed)} director{'y' if len(fixed) == 1 else 'ies'}"
            ),
        )
    return CheckResult(
        name="gitattributes",
        status="ok",
        message=".gitattributes files",
    )


_ROOT_GITIGNORE_ENTRIES = [
    ".agent/.cache-*.db",
    ".agent/.sync-logs/",
    ".ci/pytest-output.log",
]


def _check_gitignore(root: Path, repo_root: Path | None = None) -> CheckResult:
    """Check #4: Ensure .gitignore files have required entries.

    Manages both internal tracker .gitignore files and root .gitignore
    entries for tracker ephemeral files (caches, sync logs).
    """
    checks = [
        (root / "tracker" / ".gitignore", "config.yaml"),
        (root / "tracker-workspace" / "stealth" / ".gitignore", "*.ops"),
    ]
    fixed: list[str] = []

    for gi_path, required_line in checks:
        if gi_path.exists():
            content = gi_path.read_text()
            if required_line not in content:
                with open(gi_path, "a") as f:
                    if content and not content.endswith("\n"):
                        f.write("\n")
                    f.write(required_line + "\n")
                fixed.append(str(gi_path))
        else:
            gi_path.write_text(required_line + "\n")
            fixed.append(str(gi_path))

    # Manage root .gitignore for tracker ephemeral files
    if repo_root is not None:
        root_gi = repo_root / ".gitignore"
        existing = root_gi.read_text() if root_gi.exists() else ""
        missing = [e for e in _ROOT_GITIGNORE_ENTRIES if e not in existing]
        if missing:
            with open(root_gi, "a") as f:
                if existing and not existing.endswith("\n"):
                    f.write("\n")
                f.write("# Tracker ephemeral files\n")
                for entry in missing:
                    f.write(entry + "\n")
            fixed.append("root .gitignore")

    if fixed:
        return CheckResult(
            name="gitignore",
            status="fixed",
            message=f".gitignore — fixed {len(fixed)} file{'s' if len(fixed) != 1 else ''}",
        )
    return CheckResult(
        name="gitignore",
        status="ok",
        message=".gitignore files",
    )


def _config_notices(root: Path) -> tuple[str, ...]:
    """The settings ``load_config`` read and did not apply (``notices``).

    A config the loader cannot load says nothing here: checks 7 and 10c
    report why it cannot.
    """
    from hypergumbo_tracker.models import load_config

    try:
        return load_config(root / "tracker").notices
    except Exception:  # reported by the checks that own it (7, 10c)
        return ()


def _check_config_template(root: Path) -> CheckResult:
    """Check #5: Create config.yaml.template from built-in defaults if missing.

    The template is a version-controlled governance file that shows users
    what configuration options are available. If it doesn't exist, we
    auto-create it from built-in defaults so users can see and customize it.
    """
    template = root / "tracker" / "config.yaml.template"
    if template.exists():
        notices = _config_notices(root)
        if notices:
            return CheckResult(
                name="config_template",
                status="warn",
                message=notices[0],
                details=list(notices[1:]),
            )
        return CheckResult(
            name="config_template",
            status="ok",
            message="config.yaml.template found",
        )

    # Auto-create from built-in defaults
    tracker_dir = root / "tracker"
    tracker_dir.mkdir(parents=True, exist_ok=True)

    from hypergumbo_tracker.models import _DEFAULT_CONFIG_RAW

    template.write_text(
        "# Tracker configuration template (auto-generated from built-in defaults)\n"
        "# Customize this file and rename to config.yaml to override defaults.\n"
        "# See docs for available options.\n"
        + yaml.dump(_DEFAULT_CONFIG_RAW, default_flow_style=False, sort_keys=False)
    )

    return CheckResult(
        name="config_template",
        status="fixed",
        message="config.yaml.template created from built-in defaults",
    )


def _check_config_yaml(root: Path, repo_root: Path | None = None) -> CheckResult:
    """Check #6: Ensure the AUTHORITATIVE config exists and is parseable YAML.

    Under host protection the in-repo file is ignored by the loader, so
    creating or repairing it here would be theatre. The protected file lives
    under ``/etc`` and only root can create it — check 10c prints those
    commands — so this check degrades to reporting.
    """
    config_path, protected = authoritative_config(root, repo_root)
    template_path = root / "tracker" / "config.yaml.template"

    if protected:
        if not config_path.is_file():
            return CheckResult(
                name="config_yaml",
                status="error",
                message="Protected config.yaml is missing — the tracker will REFUSE to load",
                details=[f"  expected: {config_path}", "See the protected_config check for the commands."],
            )
        try:
            with open(config_path) as f:
                parsed = yaml.safe_load(f)
            if not isinstance(parsed, dict):
                raise yaml.YAMLError("config must be a YAML mapping")
        except (yaml.YAMLError, OSError) as e:
            return CheckResult(
                name="config_yaml",
                status="error",
                message=f"Protected config.yaml is not usable: {e}",
                details=[f"  {config_path}"],
            )
        return CheckResult(
            name="config_yaml",
            status="ok",
            message=f"config.yaml (host-protected: {config_path})",
        )

    if not config_path.exists():
        if template_path.exists():
            shutil.copy2(template_path, config_path)
            config_lock(config_path)
            return CheckResult(
                name="config_yaml",
                status="fixed",
                message="config.yaml — copied from template",
            )
        return CheckResult(
            name="config_yaml",
            status="warn",
            message="config.yaml not found (no template to copy from)",
            details=["Using built-in defaults. Create config.yaml for customization."],
        )

    # File exists — check if it parses as YAML
    try:
        with open(config_path) as f:
            parsed = yaml.safe_load(f)
        if parsed is None:
            # Empty file — treat as unparseable
            raise yaml.YAMLError("empty config file")
        if not isinstance(parsed, dict):
            raise yaml.YAMLError("config must be a YAML mapping")
    except yaml.YAMLError:
        # Rename and copy from template
        old_path = config_path.with_suffix(".yaml.old")
        config_path.rename(old_path)
        if template_path.exists():
            shutil.copy2(template_path, config_path)
            config_lock(config_path)
            return CheckResult(
                name="config_yaml",
                status="fixed",
                message="config.yaml — renamed broken file to .old, copied from template",
                details=[f"Backup: {old_path}"],
            )
        return CheckResult(
            name="config_yaml",
            status="warn",
            message="config.yaml was unparseable — renamed to .old",
            details=[
                f"Backup: {old_path}",
                "No template available to copy from. Using built-in defaults.",
            ],
        )

    return CheckResult(
        name="config_yaml",
        status="ok",
        message="config.yaml",
    )


def _check_config_validation(
    root: Path, repo_root: Path | None = None
) -> CheckResult:
    """Check #7: Validate the AUTHORITATIVE config against TrackerConfig schema.

    Validating the in-repo file under host protection gets the answer wrong in
    both directions — a green report on a broken protected config, and a red
    one on a stale in-repo file the loader never opens.
    """
    config_path, protected = authoritative_config(root, repo_root)
    if not config_path.exists():
        return CheckResult(
            name="config_validation",
            status="ok",
            message="Config validation skipped (no config.yaml)",
        )

    try:
        with open(config_path) as f:
            raw = yaml.safe_load(f)
        if not isinstance(raw, dict):
            return CheckResult(
                name="config_validation",
                status="error",
                message="Config validation failed: not a YAML mapping",
            )
        parsed = _parse_config_dict(raw)
    except yaml.YAMLError as e:
        return CheckResult(
            name="config_validation",
            status="error",
            message=f"Config validation failed: YAML parse error: {e}",
        )
    except ConfigValidationError as e:
        return CheckResult(
            name="config_validation",
            status="error",
            message=f"Config validation failed: {e}",
            details=[f"Fix the errors in {config_path}"],
        )
    except (AttributeError, TypeError, ValueError) as e:
        # ``_parse_config_dict`` type-checks the VALUES it understands but not
        # the shape of the containers around them, so a config whose ``kinds``
        # is a scalar reaches ``.items()`` and raises AttributeError. A
        # diagnostic that dies with a traceback is the one failure mode a
        # setup wizard may not have — it is what a human runs precisely when
        # the config is already wrong.
        return CheckResult(
            name="config_validation",
            status="error",
            message=f"Config validation failed: malformed config ({type(e).__name__}: {e})",
            details=[f"Fix the errors in {config_path}"],
        )

    if parsed.renamed_keys:
        # Read and applied under the former name, so not an error; reported
        # so the file moves to the current name (ADR-0067).
        return CheckResult(
            name="config_validation",
            status="warn",
            message=f"Config validation passed; renamed: {parsed.renamed_keys[0]}",
            details=[
                *[f"renamed: {r}" for r in parsed.renamed_keys[1:]],
                f"The former name is still read. Rename it in {config_path}, "
                "or run 'htrac setup configure', which writes the current name.",
            ],
        )
    return CheckResult(
        name="config_validation",
        status="ok",
        message="Config validation passed",
    )


def _check_config_drift(root: Path, repo_root: Path | None = None) -> CheckResult:
    """Check #8: Compare the AUTHORITATIVE config against the tracked template.

    The template stays in-repo (it is tracked governance, and CI loads it
    directly); only the live config moves under host protection. Drift between
    the two is exactly as meaningful there as it is in the unprotected case.
    """
    config_path, _protected = authoritative_config(root, repo_root)
    template_path = root / "tracker" / "config.yaml.template"

    if not config_path.exists() or not template_path.exists():
        return CheckResult(
            name="config_drift",
            status="ok",
            message="Config drift check skipped (need both config.yaml and template)",
        )

    try:
        with open(config_path) as f:
            config_raw = yaml.safe_load(f) or {}
        with open(template_path) as f:
            template_raw = yaml.safe_load(f) or {}
    except yaml.YAMLError:
        return CheckResult(
            name="config_drift",
            status="ok",
            message="Config drift check skipped (YAML parse error)",
        )

    config_kinds = set((config_raw.get("kinds") or {}).keys())
    template_kinds = set((template_raw.get("kinds") or {}).keys())

    in_config_only = config_kinds - template_kinds
    in_template_only = template_kinds - config_kinds

    if not in_config_only and not in_template_only:
        return CheckResult(
            name="config_drift",
            status="ok",
            message="Config matches template",
        )

    details: list[str] = []
    if in_config_only:
        details.append(f"Kinds in config only: {sorted(in_config_only)}")
    if in_template_only:
        details.append(f"Kinds in template only: {sorted(in_template_only)}")

    return CheckResult(
        name="config_drift",
        status="warn",
        message="Config/template kind drift detected",
        details=details,
    )


def _check_actor_resolution(
    root: Path, repo_root: Path | None = None
) -> CheckResult:
    """Check #9: Report how the current OS user resolves.

    Running as the agent account is a WARNING on a single-user box (the user
    probably did not mean to be an agent) but the EXPECTED state on a two-user
    box, where the agent account exists precisely so it can run the tracker.
    Warning unconditionally would give every agent-side run of the wizard a
    permanent yellow line that no action could clear, which is how a report
    teaches people to stop reading it.
    """
    config_path, _protected = authoritative_config(root, repo_root)
    by, username = resolve_actor(agent_patterns_for(root / "tracker"))

    if is_person(by):
        return CheckResult(
            name="actor_resolution",
            status="ok",
            message=f"Actor resolution: '{username}' is a person",
        )

    blocked = "Commands reserved to a person (lock, stealth, discuss --clear) are blocked."
    if _detect_shared_group(root) is not None:
        return CheckResult(
            name="actor_resolution",
            status="ok",
            message=f"Actor resolution: '{username}' is the agent account (two-user setup)",
            details=[blocked, "Run those from the person's account."],
        )

    return CheckResult(
        name="actor_resolution",
        status="warn",
        message=f"Current user '{username}' matches agent pattern",
        details=[
            blocked,
            "No shared group was detected, so this looks like a single-user",
            "setup running under an agent-shaped username. To fix, edit",
            f"actor_resolution.agent_usernames in {config_path}",
        ],
    )


def _check_config_ownership(
    root: Path, repo_root: Path | None = None
) -> CheckResult:
    """Check #10: Verify the in-repo config.yaml is owned by the human user.

    Config files control governance (agent patterns, stop hook behavior,
    status lifecycle). The human user should own them so the agent can
    read but not modify governance settings.

    If the current user is human, auto-fix ownership. If agent, warn.

    DEFENCE IN DEPTH ONLY, and inert under host protection. Ownership and mode
    cannot actually stop an agent that can write the containing directory, and
    once ``/etc/hypergumbo-tracker`` is in force the loader does not read these
    files at all — chasing their owner would be busywork that reads like
    security. Check 10c tells the human to delete the leftovers instead.
    """
    authoritative, protected = authoritative_config(root, repo_root)
    config_paths = [
        root / "tracker" / "config.yaml",
        root / "tracker-workspace" / "config.yaml",
    ]
    existing = [p for p in config_paths if p.exists()]
    if protected:
        return CheckResult(
            name="config_ownership",
            status="ok",
            message="Config ownership check skipped (host-protected config in force)",
        )
    if not existing:
        return CheckResult(
            name="config_ownership",
            status="ok",
            message="Config ownership check skipped (no config.yaml yet)",
        )

    by, username = resolve_actor(agent_patterns_for(root / "tracker"))
    current_uid = os.getuid()

    # Check if any config is NOT owned by the current human user
    if not is_person(by):
        wrong_owner = [p for p in existing if p.stat().st_uid == current_uid]
        if wrong_owner:
            return CheckResult(
                name="config_ownership",
                status="warn",
                message="config.yaml is owned by the agent user",
                details=[
                    "Config controls governance settings and should be owned",
                    "by the person's account. From the person's account, run:",
                    f"  sudo chown $(whoami) {' '.join(str(p) for p in wrong_owner)}",
                ],
            )
        return CheckResult(
            name="config_ownership",
            status="ok",
            message="config.yaml ownership looks correct",
        )

    # Current user is human — fix ownership if needed
    fixed: list[str] = []
    for p in existing:
        if p.stat().st_uid != current_uid:
            try:
                os.chown(p, current_uid, -1)
                fixed.append(str(p))
            except OSError:
                # chown failed — try copy-delete-rename fallback.
                # A copy creates a new file owned by the current user.
                # Deleting the original works in group-writable dirs
                # without sticky bit.
                tmp_path = p.with_suffix(".yaml.tmp")
                try:
                    shutil.copy2(p, tmp_path)
                    p.unlink()
                    tmp_path.rename(p)
                    config_lock(p)
                    fixed.append(str(p))
                except OSError:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    return CheckResult(
                        name="config_ownership",
                        status="warn",
                        message="Cannot fix config.yaml ownership (permission denied)",
                        details=[
                            "Run with sudo to fix:",
                            f"  sudo chown {username} {' '.join(str(p) for p in existing)}",
                        ],
                    )
    if fixed:
        return CheckResult(
            name="config_ownership",
            status="fixed",
            message=f"config.yaml ownership — fixed {len(fixed)} file{'s' if len(fixed) != 1 else ''}",
        )
    return CheckResult(
        name="config_ownership",
        status="ok",
        message="config.yaml owned by the person's account",
    )


def _check_protected_config(root: Path, repo_root: Path | None = None) -> CheckResult:
    """Check #10c: host-protected config (``/etc/hypergumbo-tracker``).

    File ownership and mode cannot protect ``config.yaml`` from an agent that
    can write the containing directory — and it must be able to, since
    ``tag_catalog`` writes there atomically. This check reports whether the host
    has opted into the one location the agent cannot reach, and prints the exact
    commands when it has not.

    ADVISORY ONLY, in both directions. It never creates or edits anything under
    ``/etc``: that needs root, and a setup step that silently acquires root is
    its own governance problem.
    """
    from hypergumbo_tracker import protected_config as pc
    from hypergumbo_tracker.protected_config import (
        ProtectedConfigError,
        find_protected_config,
        legible_repo_id,
        protection_enabled,
    )

    PROTECTED_ROOT = pc.PROTECTED_ROOT

    if repo_root is None:
        git_dir = _find_git_dir(root)
        repo_root = git_dir.parent if git_dir is not None else None
    if repo_root is None:
        return CheckResult(
            name="protected_config",
            status="ok",
            message="Protected config check skipped (not a git repo)",
        )

    target = PROTECTED_ROOT / legible_repo_id(repo_root)
    if not protection_enabled():
        return CheckResult(
            name="protected_config",
            status="warn",
            message=f"Not using a host-protected config ({PROTECTED_ROOT} absent)",
            details=[
                "The in-repo config.yaml CANNOT be protected from the agent by",
                "file permissions: replacing a file needs write on its DIRECTORY,",
                "and the agent must be able to write there. To opt in, as root:",
                f"  sudo mkdir -p {target}",
                f"  sudo cp {root / 'tracker' / 'config.yaml'} {target}/config.yaml",
                f"  sudo chown -R root:root {PROTECTED_ROOT}",
                f"  sudo chmod 755 {PROTECTED_ROOT} {target}",
                f"  sudo chmod 644 {target}/config.yaml",
                "Once the root directory exists, a repo with no config under it",
                "REFUSES to load rather than falling back to the in-repo file.",
            ],
        )

    try:
        found = find_protected_config(repo_root)
    except ProtectedConfigError as exc:
        return CheckResult(
            name="protected_config",
            status="error",
            message="Ambiguous protected config",
            details=[str(exc)],
        )
    if found is None:
        return CheckResult(
            name="protected_config",
            status="error",
            message="Host uses protected configs but this repo has none — tracker will REFUSE to load",
            details=[
                f"  expected: {target}/config.yaml",
                "As root:",
                f"  sudo mkdir -p {target}",
                f"  sudo cp {root / 'tracker' / 'config.yaml'} {target}/config.yaml",
                f"  sudo chmod 755 {target} && sudo chmod 644 {target}/config.yaml",
            ],
        )

    current_uid = os.getuid()
    problems = [
        str(p)
        for p in (found, found.parent, PROTECTED_ROOT)
        if p.stat().st_uid == current_uid or (p.stat().st_mode & 0o022)
    ]
    if problems:
        return CheckResult(
            name="protected_config",
            status="warn",
            message="Protected config is reachable by this user — protection is not in force",
            details=[
                "Owned by this user, or group/other-writable:",
                *(f"  {p}" for p in problems),
                "As root:  sudo chown -R root:root " + str(PROTECTED_ROOT),
                "          sudo chmod -R go-w " + str(PROTECTED_ROOT),
            ],
        )
    leftovers = [
        str(c)
        for c in (
            root / "tracker" / "config.yaml",
            root / "tracker-workspace" / "config.yaml",
        )
        if c.exists()
    ]
    if leftovers:
        return CheckResult(
            name="protected_config",
            status="warn",
            message="Host-protected config in force, but in-repo config.yaml files remain",
            details=[
                f"Authoritative (in use): {found}",
                "IGNORED by the loader — kept only to mislead the next reader:",
                *(f"  {c}" for c in leftovers),
                "Delete them once you have confirmed the protected copy is correct:",
                "  rm " + " ".join(leftovers),
            ],
        )
    return CheckResult(
        name="protected_config",
        status="ok",
        message=f"Host-protected config in force ({found})",
    )


def _writers_other_than(path: Path, uid: int) -> list[str]:
    """Path components some user other than ``uid`` (or root) can modify.

    Modifying a file needs write on its DIRECTORY, so this walks from the
    target up to ``/`` and reports every component that is group- or
    other-writable, or owned by a different non-root user.

    **Ownership is the limb that matters here and a mode-only check misses it
    entirely.** An agent's package tree can be 0755 the whole way down —
    nothing is group-writable — yet every component is owned by the agent
    account, so the agent may rewrite any of it at will while a
    permissions-only audit reports all clear. root-owned
    components are treated as safe: root is already trusted by anyone running
    ``sudo``, and ``/`` and ``/home`` would otherwise be flagged forever.

    A world-writable directory carrying the STICKY bit (``/tmp``, mode 1777) is
    likewise safe and must not be flagged: sticky restricts delete and rename
    to the entry's owner, and replacing a file needs exactly those. Without
    this exemption everything under ``/tmp`` is a false positive — including
    the fixtures this function's own tests build.
    """
    problems: list[str] = []
    current = path.resolve()
    while True:
        try:
            st = current.stat()
        except OSError:  # pragma: no cover - unreadable component
            break
        sticky_dir = bool(st.st_mode & 0o1000) and current.is_dir()
        if st.st_mode & 0o022 and not sticky_dir:
            problems.append(f"{current} is group/other-writable (mode {st.st_mode & 0o777:o})")
        elif st.st_uid not in (uid, 0):
            try:
                owner = pwd.getpwuid(st.st_uid).pw_name
            except KeyError:  # pragma: no cover - orphaned uid
                owner = f"uid {st.st_uid}"
            problems.append(f"{current} is owned by {owner}")
        if current == current.parent:
            break
        current = current.parent
    return problems


def _check_install_provenance(
    root: Path, repo_root: Path | None = None
) -> CheckResult:
    """Check #23: report who can modify the tracker code that is running.

    **This is an ACCIDENT GUARD, NOT A SECURITY CONTROL, and the distinction is
    not pedantic.** The check lives inside the artifact it is checking, so an
    agent that can rewrite the package can rewrite this function too. It cannot
    defend against a hostile agent and does not claim to. What it does is catch
    the ordinary mistake: a human running person-authority commands out of the
    agent's virtualenv (history: INV-hivog).

    Why it matters at all: commands gated on human authority (``init``,
    ``lock``, ``stealth``, ``reconcile-reset``, ``fork-setup``, ``configure``)
    decide what that authority means in code. Run them from an agent-writable
    install and the decision is the agent's. It bites hardest during opt-in to
    the host-protected config, because check 10c composes the ``sudo`` commands
    the human then pastes -- including the destination path under ``/etc``.

    The real defence is an install the agent cannot write: a NON-EDITABLE
    install, under the human's own account, from a reviewed commit. Content
    addressing does the work -- an agent cannot make a pinned SHA contain
    different bytes -- so the trust rests on the review, not on this code.
    """
    import hypergumbo_tracker

    pkg_dir = Path(hypergumbo_tracker.__file__).resolve().parent
    config_path, _protected = authoritative_config(root, repo_root)
    by, username = resolve_actor(agent_patterns_for(root / "tracker"))

    in_checkout = repo_root is not None and str(pkg_dir).startswith(
        str(repo_root.resolve()) + os.sep
    )
    shape = "editable, from the checkout" if in_checkout else "installed"

    if not is_person(by):
        return CheckResult(
            name="install_provenance",
            status="ok",
            message=f"Running as agent from {pkg_dir} ({shape})",
        )

    problems = _writers_other_than(pkg_dir, os.getuid())
    if not problems:
        return CheckResult(
            name="install_provenance",
            status="ok",
            message=f"The code that decides a person's authority is writable only by {username} ({shape})",
        )

    return CheckResult(
        name="install_provenance",
        status="warn",
        message="Commands reserved to a person are running from code another account can modify",
        details=[
            f"Running: {pkg_dir} ({shape})",
            *(f"  {p}" for p in problems[:6]),
            "",
            "Install the tracker under your OWN account, non-editable, from a",
            "commit you have reviewed -- then run commands reserved to a person from",
            "that copy only, by absolute path. 'htrac setup' prints the exact",
            "commands when run as the agent.",
            "NOTE: this check cannot detect a hostile agent -- it lives in the",
            "code it is checking. It catches the accident, not the attack.",
        ],
    )


def _check_config_permissions(
    root: Path, repo_root: Path | None = None
) -> CheckResult:
    """Check #10b: Verify the in-repo config.yaml is read-only (0444).

    0444 matters for a reason narrower than it looks: it stops an in-place
    write by a group member. It does NOT stop a create-and-rename in the
    group-writable tracker directory, which is why the host-protected layer
    exists. Under that layer this check is inert (see #10).

    If the current user is human and mode isn't 0444, auto-fix.
    If agent, warn with instructions.
    """
    authoritative, protected = authoritative_config(root, repo_root)
    config_paths = [
        root / "tracker" / "config.yaml",
        root / "tracker-workspace" / "config.yaml",
    ]
    existing = [p for p in config_paths if p.exists()]
    if protected:
        return CheckResult(
            name="config_permissions",
            status="ok",
            message="Config permissions check skipped (host-protected config in force)",
        )
    if not existing:
        return CheckResult(
            name="config_permissions",
            status="ok",
            message="Config permissions check skipped (no config.yaml yet)",
        )

    by, username = resolve_actor(agent_patterns_for(root / "tracker"))

    wrong_mode: list[Path] = []
    for p in existing:
        mode = p.stat().st_mode & 0o777
        if mode != 0o444:
            wrong_mode.append(p)

    if not wrong_mode:
        return CheckResult(
            name="config_permissions",
            status="ok",
            message="config.yaml is read-only (0444)",
        )

    if not is_person(by):
        return CheckResult(
            name="config_permissions",
            status="warn",
            message="config.yaml is not read-only (0444)",
            details=[
                "Config controls governance settings and should be read-only.",
                "From the person's account, run:",
                *(f"  chmod 444 {p}" for p in wrong_mode),
            ],
        )

    # Human — auto-fix
    fixed: list[str] = []
    for p in wrong_mode:
        config_lock(p)
        fixed.append(str(p))

    return CheckResult(
        name="config_permissions",
        status="fixed",
        message=f"config.yaml permissions — fixed {len(fixed)} file{'s' if len(fixed) != 1 else ''}",
    )


def _check_home_traversable(
    root: Path, repo_root: Path | None = None
) -> CheckResult:
    """Check #11: Verify home directory is traversable for two-user setups.

    When the repo lives under the current user's home directory and a
    two-user setup is active, the other user needs at least execute
    permission on the home directory to traverse into the repo.

    Only active when ``_detect_shared_group`` returns a non-None gid,
    indicating a two-user setup is intended.
    """
    import stat

    if repo_root is None:
        return CheckResult(
            name="home_traversable",
            status="ok",
            message="Home traversal check skipped (no git repo)",
        )

    shared_gid = _detect_shared_group(root)
    if shared_gid is None:
        return CheckResult(
            name="home_traversable",
            status="ok",
            message="Home traversal check skipped (single-user setup)",
        )

    home = Path.home()
    try:
        resolved_repo = repo_root.resolve()
        resolved_home = home.resolve()
    except OSError:
        return CheckResult(
            name="home_traversable",
            status="ok",
            message="Home traversal check skipped (path resolution failed)",
        )

    if not str(resolved_repo).startswith(str(resolved_home) + "/"):
        return CheckResult(
            name="home_traversable",
            status="ok",
            message="Repo is not under home directory",
        )

    # Repo is under home — check traversal permissions
    try:
        home_stat = home.stat()
    except OSError:
        return CheckResult(
            name="home_traversable",
            status="ok",
            message="Home traversal check skipped (cannot stat home)",
        )
    mode = home_stat.st_mode

    # Check world-execute first (anyone can traverse)
    if mode & stat.S_IXOTH:
        return CheckResult(
            name="home_traversable",
            status="ok",
            message="Home directory is world-traversable",
        )

    # Check group-execute with matching group
    if (mode & stat.S_IXGRP) and home_stat.st_gid == shared_gid:
        return CheckResult(
            name="home_traversable",
            status="ok",
            message="Home directory is group-traversable",
        )

    # Not traversable — figure out group name for the warning
    try:
        group_name = grp.getgrgid(shared_gid).gr_name
        group_hint = f" (group '{group_name}')"
    except KeyError:
        group_hint = f" (gid {shared_gid})"

    return CheckResult(
        name="home_traversable",
        status="warn",
        message=f"Home directory blocks other-user traversal{group_hint}",
        details=[
            f"Repo is under {home} which is not traversable by the",
            "other user. The other user cannot reach the repo.",
            f"Fix: sudo chmod o+x {home}",
        ],
    )


def _check_group_permissions(
    root: Path, repo_root: Path | None = None
) -> CheckResult:
    """Check #12: Verify/fix two-user group setup on writable directories.

    Checks whether tracker-workspace (which holds tui_preferences.json),
    .ops, stealth, and .git/ directories have a shared group with
    group-write and setgid permissions.  The .git/ directory is included
    because ``htrac sync`` creates branches, commits, and pushes — all
    of which require write access to .git/refs/heads/, .git/objects/,
    and .git/logs/.

    When directories are owned by the current user, auto-fixes group,
    group-write, and setgid permissions. Falls back to sudo advisory
    for directories owned by other users.

    If directories are owned by the user's primary group (not a shared
    group), the two-user setup is not active and the check passes with
    an informational message.
    """
    import stat

    ops_dirs: list[Path] = [
        root / "tracker" / ".ops",
        root / "tracker-workspace",
        root / "tracker-workspace" / ".ops",
        root / "tracker-workspace" / "stealth",
    ]
    # Include .git/ subdirectories that sync needs to write to
    if repo_root is not None:
        git_dir = repo_root / ".git"
        if git_dir.is_dir():
            for sub in ("refs/heads", "refs/tags", "objects", "logs"):
                candidate = git_dir / sub
                if candidate.is_dir():
                    ops_dirs.append(candidate)
    existing = [d for d in ops_dirs if d.exists()]
    if not existing:
        return CheckResult(
            name="group_permissions",
            status="ok",
            message="Group check skipped (no .ops directories yet)",
        )

    current_uid = os.getuid()
    current_user = pwd.getpwuid(current_uid).pw_name
    current_primary_gid = pwd.getpwuid(current_uid).pw_gid

    auto_fixed: list[str] = []
    needs_sudo: list[str] = []
    shared_group_detected = False
    detected_group: str | None = None

    for d in existing:
        st = d.stat()
        dir_gid = st.st_gid

        # If the directory group is the user's primary group, two-user
        # setup hasn't been configured — that's fine, not an error.
        if dir_gid == current_primary_gid:
            continue

        # A non-primary group means someone ran chgrp — two-user setup
        # is intended. Verify it's correct.
        shared_group_detected = True
        try:
            group_name = grp.getgrgid(dir_gid).gr_name
            detected_group = group_name
        except KeyError:
            needs_sudo.append(f"{d}: owned by unknown gid {dir_gid}")
            continue

        # Check current user is in the group
        try:
            group_members = grp.getgrgid(dir_gid).gr_mem
            # Also check if it's the user's primary group (won't appear in gr_mem)
            user_in_group = (
                current_user in group_members or current_primary_gid == dir_gid
            )
            if not user_in_group:
                needs_sudo.append(
                    f"{d}: user '{current_user}' is not in group '{group_name}'"
                )
                continue
        except KeyError:
            pass

        # Check and auto-fix group-write and setgid
        mode = st.st_mode
        missing_write = not (mode & stat.S_IWGRP)
        missing_setgid = not (mode & stat.S_ISGID)

        if not missing_write and not missing_setgid:
            continue

        # Can we auto-fix? Only if we own the directory.
        if st.st_uid == current_uid:
            new_mode = mode
            if missing_write:
                new_mode |= stat.S_IWGRP
            if missing_setgid:
                new_mode |= stat.S_ISGID
            try:
                os.chmod(d, new_mode)
                auto_fixed.append(str(d))
            except OSError:
                if missing_write:
                    needs_sudo.append(f"{d}: missing group-write permission")
                if missing_setgid:
                    needs_sudo.append(f"{d}: missing setgid bit")
        else:
            if missing_write:
                needs_sudo.append(f"{d}: missing group-write permission")
            if missing_setgid:
                needs_sudo.append(f"{d}: missing setgid bit")

    # Also fix file permissions in shared-group directories (not just dirs).
    # Files restored by git checkout/merge lose group-write bits because git
    # only stores 0644/0755. Fix files owned by the current user that lack
    # g+rw in the same directories we already checked.
    if shared_group_detected:
        for d in existing:
            if not d.is_dir():
                continue
            for f in d.iterdir():
                try:
                    if not f.is_file():
                        continue
                    fst = f.stat()
                except OSError:
                    continue
                if f.name in _MODE_MANAGED_FILENAMES:
                    continue
                if fst.st_uid != current_uid:
                    continue
                fmode = fst.st_mode
                missing_grw = not (fmode & stat.S_IRGRP and fmode & stat.S_IWGRP)
                if missing_grw:
                    new_fmode = fmode | stat.S_IRGRP | stat.S_IWGRP
                    try:
                        os.chmod(f, new_fmode)
                        auto_fixed.append(str(f))
                    except OSError:
                        needs_sudo.append(f"{f}: missing group-read/write permission")

    if not shared_group_detected:
        return CheckResult(
            name="group_permissions",
            status="ok",
            message="Single-user setup (no shared group on .ops directories)",
        )

    if needs_sudo:
        grp_label = detected_group or "GROUP"
        fix_lines = [
            *needs_sudo,
        ]
        if auto_fixed:
            fix_lines.append("")
            fix_lines.append(f"Auto-fixed {len(auto_fixed)} director{'y' if len(auto_fixed) == 1 else 'ies'}")
        fix_lines.extend([
            "",
            "Fix with (as a user with sudo):",
            f"  sudo chgrp -R {grp_label}"
            " .agent/tracker .agent/tracker-workspace",
            "  sudo chmod -R g+rws .agent/tracker/.ops"
            " .agent/tracker-workspace"
            " .agent/tracker-workspace/.ops"
            " .agent/tracker-workspace/stealth",
        ])
        if repo_root is not None and (repo_root / ".git").is_dir():
            fix_lines.extend([
                f"  sudo chgrp -R {grp_label} .git/",
                "  sudo chmod -R g+w .git/",
                "  sudo find .git/ -type d -exec chmod g+s {} +",
            ])
        return CheckResult(
            name="group_permissions",
            status="error",
            message=f"Two-user group setup has {len(needs_sudo)} problem{'s' if len(needs_sudo) != 1 else ''}",
            details=fix_lines,
        )

    if auto_fixed:
        return CheckResult(
            name="group_permissions",
            status="fixed",
            message=f"Auto-fixed group permissions on {len(auto_fixed)} director{'y' if len(auto_fixed) == 1 else 'ies'}",
        )

    return CheckResult(
        name="group_permissions",
        status="ok",
        message="Two-user group setup is correct",
    )


def _check_shared_repository(root: Path, repo_root: Path | None) -> CheckResult:
    """Check #12b: Ensure core.sharedRepository=group in shared-group setups.

    When a two-user setup is active (shared gid detected on .ops dirs),
    git must be told to create group-writable objects and refs.  Without
    this, files written by one user (e.g. the agent during auto-sync) are
    mode 0644/0600 and the other user cannot overwrite them, causing
    'unable to create …/objects/…' errors on the next push or fetch.

    Auto-fixes by writing the setting to local .git/config.  Falls back
    to --global if the local config is not writable.
    """
    if repo_root is None:
        return CheckResult(
            name="shared_repository",
            status="ok",
            message="core.sharedRepository check skipped (no git repo)",
        )

    shared_gid = _detect_shared_group(root)
    if shared_gid is None:
        return CheckResult(
            name="shared_repository",
            status="ok",
            message="core.sharedRepository check skipped (single-user setup)",
        )

    # Read current value
    try:
        result = subprocess.run(  # nosec B603, B607
            ["git", "config", "--get", "core.sharedRepository"],  # noqa: S607
            capture_output=True,
            text=True,
            cwd=str(repo_root),
            timeout=5,
        )
        current = result.stdout.strip().lower()
    except (OSError, subprocess.TimeoutExpired):
        return CheckResult(
            name="shared_repository",
            status="warn",
            message="Could not read git config core.sharedRepository",
        )

    # "group", "1", and "true" are all equivalent to group-sharing
    if current in ("group", "1", "true"):
        return CheckResult(
            name="shared_repository",
            status="ok",
            message="core.sharedRepository is set to 'group'",
        )

    # Auto-fix: try local config first, fall back to --global
    for extra_args in ([], ["--global"]):
        try:
            subprocess.run(  # noqa: S603  # nosec B603, B607
                ["git", "config", *extra_args, "core.sharedRepository", "group"],  # noqa: S607
                capture_output=True,
                text=True,
                cwd=str(repo_root),
                timeout=5,
                check=True,
            )
            scope = "global" if extra_args else "local"
            return CheckResult(
                name="shared_repository",
                status="fixed",
                message=f"core.sharedRepository set to 'group' ({scope} config)",
            )
        except (subprocess.CalledProcessError, OSError, subprocess.TimeoutExpired):
            continue

    return CheckResult(
        name="shared_repository",
        status="warn",
        message="Could not set core.sharedRepository (permission denied)",
        details=[
            "Fix with: git config core.sharedRepository group",
            "Or globally: git config --global core.sharedRepository group",
            "This is required for auto-sync to work correctly in two-user setups.",
        ],
    )

def _check_ops_writable(root: Path) -> CheckResult:
    """Check #13: Verify .ops/ directories are writable."""
    ops_dirs = [
        root / "tracker" / ".ops",
        root / "tracker-workspace" / ".ops",
        root / "tracker-workspace" / "stealth",
    ]
    not_writable: list[str] = []

    for d in ops_dirs:
        if d.exists() and not os.access(d, os.W_OK):
            not_writable.append(str(d))

    if not_writable:
        return CheckResult(
            name="ops_writable",
            status="error",
            message=f"{len(not_writable)} .ops director{'y' if len(not_writable) == 1 else 'ies'} not writable",
            details=[f"  {p}" for p in not_writable],
        )
    return CheckResult(
        name="ops_writable",
        status="ok",
        message=".ops/ directories are writable",
    )


def _ensure_safe_directory(repo_root: Path) -> bool:
    """Add repo to git's safe.directory if not already trusted.

    In a two-user setup the repo is owned by the agent user but the
    human user needs to run git commands in it. Git blocks this unless
    the repo is listed in safe.directory. Returns True if the config
    was modified.
    """
    try:
        probe = subprocess.run(  # nosec B603, B607
            ["git", "status", "--porcelain"],  # noqa: S607
            capture_output=True,
            text=True,
            cwd=str(repo_root),
        )
        if "dubious ownership" not in probe.stderr:
            return False
    except FileNotFoundError:
        return False

    # Add this repo to safe.directory (global config)
    try:
        subprocess.run(  # noqa: S603  # nosec B603, B607
            [  # noqa: S607
                "git",
                "config",
                "--global",
                "--add",
                "safe.directory",
                str(repo_root),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False
    return True


# The single git-config key for the .ops diff driver. Must match the ``diff=``
# attribute in BOTH the repo-root .gitattributes and the nested .ops ones —
# ADR-0013 names it ``tracker``.
_TEXTCONV_CONFIG_KEY = "diff.tracker.textconv"


def _resolve_textconv_command(repo_root: Path | None) -> str:
    """Pick the textconv command for this deployment.

    In-repo, ``scripts/tracker-textconv`` is preferred: it already handles the
    console-script-then-``python -m`` fallback, so it works before and after an
    editable install. Standalone (``pip install hypergumbo-tracker`` in someone
    else's repo) there is no such script, so use the CLI subcommand documented
    in ADR-0013 §CLI.
    """
    if repo_root is not None:
        script = repo_root / "scripts" / "tracker-textconv"
        if script.exists():
            return str(script)
    return "hypergumbo-tracker textconv"


def _verify_textconv_runs(repo_root: Path | None, ops_file: Path) -> str | None:
    """Execute the configured driver; return a failure reason, or None if healthy.

    Checking only that the config key is *set* is a proxy: it passes while the
    configured command does not exist. Running the command is the behaviour.

    Two conditions, both required by git: exit 0 AND **empty stderr**. Git
    aborts the whole diff when a textconv driver writes to stderr even if it
    exits 0, which makes ``git log -p`` exit 128.
    """
    command = subprocess.run(  # noqa: S603  # nosec B603, B607
        ["git", "config", _TEXTCONV_CONFIG_KEY],  # noqa: S607
        capture_output=True, text=True, cwd=str(repo_root) if repo_root else None,
    ).stdout.strip()
    if not command:
        return "no command configured"
    try:
        proc = subprocess.run(  # noqa: S603  # nosec B603, B607
            [*shlex.split(command), str(ops_file)],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"driver could not be executed ({exc})"
    if proc.returncode != 0:
        first = (proc.stderr or proc.stdout).strip().splitlines()
        return f"driver exited {proc.returncode}: {first[0] if first else '(no output)'}"
    if proc.stderr:
        return (
            "driver wrote to stderr; git aborts diffs in that case: "
            f"{proc.stderr.strip().splitlines()[0]}"
        )
    if not proc.stdout.strip():
        return "driver produced no output"
    return None


def _check_textconv(root: Path, repo_root: Path | None) -> CheckResult:
    """Check #14: Git textconv driver for .ops files.

    When running as the human user in a repo owned by the agent user,
    git may block access due to safe.directory restrictions. The wizard
    auto-adds the repo to safe.directory if needed. If the local
    .git/config isn't writable (common in two-user setups), falls back
    to --global config.
    """
    if repo_root is None:
        return CheckResult(
            name="textconv",
            status="ok",
            message="Textconv check skipped (no git repo)",
        )

    fixed: list[str] = []

    # Ensure git trusts this repo (two-user setup: repo may be owned by
    # a different user, triggering safe.directory protection).
    safe_dir_fixed = _ensure_safe_directory(repo_root)
    if safe_dir_fixed:
        fixed.append("safe.directory")

    # Check git config for the textconv driver.
    #
    # ONE attribute name, ``tracker``, matching ADR-0013 and the repo-root
    # .gitattributes. Do not configure a second name: the nested
    # .ops/.gitattributes files win over the root pattern by path
    # specificity, so a second name there silently overrides the working
    # driver, and a broken one makes `git log -p` exit 128 across the repo.
    try:
        result = subprocess.run(  # noqa: S603  # nosec B603, B607
            ["git", "config", _TEXTCONV_CONFIG_KEY],  # noqa: S607
            capture_output=True,
            text=True,
            cwd=str(repo_root),
        )
        if result.returncode != 0 or not result.stdout.strip():
            textconv_value = _resolve_textconv_command(repo_root)
            try:
                subprocess.run(  # noqa: S603  # nosec B603, B607
                    [  # noqa: S607
                        "git",
                        "config",
                        _TEXTCONV_CONFIG_KEY,
                        textconv_value,
                    ],
                    capture_output=True,
                    text=True,
                    cwd=str(repo_root),
                    check=True,
                )
                fixed.append("textconv driver")
            except subprocess.CalledProcessError:
                # Deliberately NOT falling back to `git config --global`.
                # This is a per-repo concern; writing it machine-wide leaks a
                # driver definition into every other repo the user touches and
                # outlives this checkout. Local-first means local-only here.
                return CheckResult(
                    name="textconv",
                    status="warn",
                    message="Could not configure textconv driver (repo config not writable)",
                    details=[
                        f"Set it by hand: git config --local {_TEXTCONV_CONFIG_KEY} "
                        f"{_resolve_textconv_command(repo_root)!r}",
                        "Not writing to --global: a per-repo driver does not belong "
                        "in machine-wide config.",
                    ],
                )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return CheckResult(
            name="textconv",
            status="warn",
            message="Could not configure textconv driver",
            details=["git config command failed"],
        )

    # Check .gitattributes in .ops dirs for diff=tracker
    diff_line = "*.ops diff=tracker"
    ops_dirs = [
        root / "tracker" / ".ops",
        root / "tracker-workspace" / ".ops",
    ]
    for ops_dir in ops_dirs:
        ga_path = ops_dir / ".gitattributes"
        if ga_path.exists():
            content = ga_path.read_text()
            if diff_line not in content:
                with open(ga_path, "a") as f:
                    if content and not content.endswith("\n"):
                        f.write("\n")
                    f.write(diff_line + "\n")
                fixed.append(str(ops_dir))
        else:
            ga_path.write_text(diff_line + "\n")
            fixed.append(str(ops_dir))

    # Manage root .gitattributes for linguist-generated + diff=tracker
    if repo_root is not None:
        root_ga = repo_root / ".gitattributes"
        _root_ga_lines = [
            ".agent/tracker/.ops/.*.ops             linguist-generated  merge=union  diff=tracker",
            ".agent/tracker-workspace/.ops/.*.ops   linguist-generated  merge=union  diff=tracker",
        ]
        existing = root_ga.read_text() if root_ga.exists() else ""
        missing = [ln for ln in _root_ga_lines if ln not in existing]
        if missing:
            with open(root_ga, "a") as f:
                if existing and not existing.endswith("\n"):
                    f.write("\n")
                for ln in missing:
                    f.write(ln + "\n")
            fixed.append("root .gitattributes")

    # BEHAVIOURAL verification, not a presence check: run the driver against a
    # real op log. Skipped only when the repo has no .ops file to feed it.
    probe = next(
        (p for d in ops_dirs if d.is_dir() for p in sorted(d.glob(".*.ops"))),
        None,
    )
    if probe is not None:
        reason = _verify_textconv_runs(repo_root, probe)
        if reason is not None:
            return CheckResult(
                name="textconv",
                status="warn",
                message="Git textconv driver is configured but does NOT work",
                details=[
                    reason,
                    f"probe file: {probe}",
                    "Effect: `git log -p` / `git diff` / `git blame` fail (exit 128) "
                    "on any .ops path.",
                    f"Expected command: {_resolve_textconv_command(repo_root)!r}",
                ],
            )

    if fixed:
        return CheckResult(
            name="textconv",
            status="fixed",
            message=f"Git textconv driver configured and verified ({len(fixed)} fix{'es' if len(fixed) != 1 else ''})",
        )
    return CheckResult(
        name="textconv",
        status="ok",
        message="Git textconv driver (verified against a real op log)",
    )


def _check_existing_data(root: Path) -> CheckResult:
    """Check #15: Validate existing .ops files if any exist."""
    # Check if any .ops files exist
    ops_dirs = [
        root / "tracker" / ".ops",
        root / "tracker-workspace" / ".ops",
        root / "tracker-workspace" / "stealth",
    ]
    has_ops = False
    for d in ops_dirs:
        if d.exists():
            for f in d.iterdir():
                if f.name.startswith(".") and f.name.endswith(".ops"):
                    has_ops = True
                    break
        if has_ops:
            break

    if not has_ops:
        return CheckResult(
            name="existing_data",
            status="ok",
            message="No existing data to validate",
        )

    vr: ValidationResult = validate_all(root)

    details: list[str] = []
    if vr.errors:
        details.append(f"Errors ({len(vr.errors)}):")
        for e in vr.errors[:10]:
            details.append(f"  {e}")
        if len(vr.errors) > 10:
            details.append(f"  ... and {len(vr.errors) - 10} more")
    if vr.warnings:
        details.append(f"Warnings ({len(vr.warnings)}):")
        for w in vr.warnings[:10]:
            details.append(f"  {w}")
        if len(vr.warnings) > 10:
            details.append(f"  ... and {len(vr.warnings) - 10} more")

    if vr.errors:
        return CheckResult(
            name="existing_data",
            status="error",
            message=f"Data validation: {len(vr.errors)} error(s), {len(vr.warnings)} warning(s)",
            details=details,
        )

    if vr.warnings:
        return CheckResult(
            name="existing_data",
            status="warn",
            message=f"Data validation: {len(vr.warnings)} warning(s)",
            details=details,
        )

    return CheckResult(
        name="existing_data",
        status="ok",
        message="Existing data validates cleanly",
    )


# ---------------------------------------------------------------------------
# Part 2: Agentic infrastructure (writes: wrapper shim, AGENTS.md block, core.hooksPath)
# ---------------------------------------------------------------------------


_TRACKER_SHIM = """\
#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Thin wrapper for hypergumbo-tracker CLI.
# Delegates to the Python entry point if installed.

set -euo pipefail

if command -v hypergumbo-tracker &>/dev/null; then
    exec hypergumbo-tracker "$@"
fi

# Fallback: run the module, isolated (-I): plain -c/-m put the working
# directory first on sys.path, so a hypergumbo_tracker package in the
# repository this is typed in would run instead of the installed one.
if python3 -I -c "import hypergumbo_tracker" &>/dev/null 2>&1; then
    exec python3 -I -m hypergumbo_tracker.cli "$@"
fi

echo "error: hypergumbo-tracker is not installed." >&2
echo "Run: pip install -e packages/hypergumbo-tracker" >&2
exit 1
"""

_TEXTCONV_SHIM = """\
#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# Git textconv driver for hypergumbo-tracker .ops files.
# Delegates to the Python entry point if installed.

set -euo pipefail

if command -v hypergumbo-tracker-textconv &>/dev/null; then
    exec hypergumbo-tracker-textconv "$@"
fi

# Fallback: try running as module
if python3 -c "import hypergumbo_tracker" &>/dev/null 2>&1; then
    exec python3 -c "from hypergumbo_tracker.cli import textconv_main; textconv_main()" "$@"
fi

# Graceful degradation: show raw YAML with a warning
echo "# hypergumbo-tracker not installed — run dev-install for compiled diffs"
cat "$1"
"""


def _install_shim(path: Path, content: str) -> str | None:
    """Write a shim script and make it executable. Returns action taken or None."""
    if path.exists():
        if os.access(path, os.X_OK):
            return None
        path.chmod(0o755)
        return "fixed permissions"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(0o755)
    return "installed"


def _check_tracker_wrapper(
    repo_root: Path | None, config: TrackerConfig | None = None,
) -> CheckResult:
    """Check #16: Install scripts/tracker and scripts/tracker-textconv shims.

    Only when the config asks (``setup.create_wrapper_scripts``; absent key:
    yes, the behaviour of every config written before the key; built-in
    default: no). ``config`` None means the built-in defaults. The package's
    console scripts make the shims unnecessary outside the hypergumbo
    monorepo: agents run ``htrac``, and git's textconv driver runs
    ``hypergumbo-tracker textconv`` when no ``scripts/tracker-textconv``
    exists (:func:`_resolve_textconv_command`). With the key off the check
    says so in a line of its own, and leaves any shim already there alone.

    When on, auto-creates missing shims and fixes permissions on existing ones.
    """
    if repo_root is None:
        return CheckResult(
            name="tracker_wrapper",
            status="ok",
            message="Tracker wrapper check skipped (no git repo)",
        )
    if config is None:
        config = _BUILT_IN_CONFIG
    if not config.create_wrapper_scripts:
        present = [
            name for name in ("tracker", "tracker-textconv")
            if (repo_root / "scripts" / name).exists()
        ]
        state = (
            "present, not managed" if present else "not installed"
        )
        return CheckResult(
            name="tracker_wrapper",
            status="ok",
            message=(
                f"Wrapper shims {state} (setup.create_wrapper_scripts is off): "
                "use the htrac command"
            ),
        )

    actions: list[str] = []

    tracker_action = _install_shim(
        repo_root / "scripts" / "tracker", _TRACKER_SHIM,
    )
    if tracker_action:
        actions.append(f"scripts/tracker: {tracker_action}")

    textconv_action = _install_shim(
        repo_root / "scripts" / "tracker-textconv", _TEXTCONV_SHIM,
    )
    if textconv_action:
        actions.append(f"scripts/tracker-textconv: {textconv_action}")

    if actions:
        return CheckResult(
            name="tracker_wrapper",
            status="fixed",
            message="Tracker wrapper shims " + ", ".join(actions),
            details=actions,
        )
    return CheckResult(
        name="tracker_wrapper",
        status="ok",
        message="scripts/tracker and scripts/tracker-textconv found",
    )


def _check_agents_md(
    repo_root: Path | None,
    *,
    with_policy_template: bool = False,
    config: TrackerConfig | None = None,
) -> CheckResult:
    """Check #17: Inject/update managed tracker-governance block in AGENTS.md.

    If AGENTS.md exists with delimiters: replaces content between them.
    If AGENTS.md exists without delimiters: inserts block at a Tracker heading
    or appends.
    If no AGENTS.md or CLAUDE.md: creates a minimal AGENTS.md with the block.

    The block and the policy template name only statuses ``config`` offers
    (None: the built-in defaults; :func:`run_setup` passes the loaded config),
    and a concept tied to a status (``requires_status``) is not asked for when
    the config lacks that status. The engineering-rule concepts
    (``engineering_rule``: structural fix, TDD, coverage) are hypergumbo's own
    rules, not tracker usage: they are asked for only when the config's
    ``setup.check_engineering_rules`` is on (absent key: on).

    After injection, scans for tracker concepts and warns about any still
    missing (concepts outside the managed block).
    """
    if config is None:
        config = _BUILT_IN_CONFIG
    if repo_root is None:
        return CheckResult(
            name="agents_md",
            status="ok",
            message="AGENTS.md check skipped (no git repo)",
        )

    # Find the target file (prefer AGENTS.md, fall back to CLAUDE.md)
    target_path: Path | None = None
    agents_content: str | None = None
    for name in ("AGENTS.md", "CLAUDE.md"):
        path = repo_root / name
        if path.exists():
            target_path = path
            agents_content = path.read_text()
            break

    details: list[str] = []
    action = ""

    if agents_content is None:
        # No file exists — create minimal AGENTS.md
        target_path = repo_root / "AGENTS.md"
        block = (
            f"# Agent Instructions\n\n"
            f"{MANAGED_BLOCK_BEGIN}\n{render_managed_block_content(config)}\n"
            f"{MANAGED_BLOCK_END}\n"
        )
        if with_policy_template:
            block += "\n" + render_policy_template(config) + "\n"
        block += (
            "\n<!-- Add your project-specific agent policy below this line. -->\n"
        )
        target_path.write_text(block)
        action = "created"
        agents_content = block
        details.append(f"Created {target_path.name} with managed tracker-governance block.")
    else:
        # File exists — inject or update
        new_content, action = _inject_managed_block(
            agents_content, with_policy_template=with_policy_template,
            config=config,
        )
        if action:
            assert target_path is not None  # for type checker
            target_path.write_text(new_content)
            agents_content = new_content
            details.append(
                f"{action.capitalize()} managed tracker-governance block "
                f"in {target_path.name}."
            )

    # Concept scan (post-injection) — warn about anything still missing
    missing: list[str] = []
    offered = _offered_statuses(config)
    for concept_name, concept in TRACKER_CONCEPTS.items():
        required = concept.get("requires_status")
        if required is not None and required not in offered:
            continue
        if concept.get("engineering_rule") and not config.check_engineering_rules:
            continue
        found = False
        for pattern in concept["patterns"]:
            if re.search(pattern, agents_content, re.IGNORECASE):
                found = True
                break
        if not found:
            missing.append(concept_name)

    if missing:
        for concept_name in missing:
            concept = TRACKER_CONCEPTS[concept_name]
            details.append(
                f"Missing concept '{concept_name}': {concept['description']}"
            )
            details.append(concept_suggestion(concept_name, config))

    if action:
        return CheckResult(
            name="agents_md",
            status="fixed",
            message=f"AGENTS.md: managed block {action}"
            + (f" ({len(missing)} concept(s) still missing)" if missing else ""),
            details=details,
        )

    if missing:
        return CheckResult(
            name="agents_md",
            status="warn",
            message=f"AGENTS.md: {len(missing)} tracker concept(s) missing",
            details=details,
        )

    return CheckResult(
        name="agents_md",
        status="ok",
        message="AGENTS.md covers all tracker concepts",
    )


def _check_stop_hook(repo_root: Path | None) -> CheckResult:
    """Check #18: Check if stop hooks reference tracker commands."""
    if repo_root is None:
        return CheckResult(
            name="stop_hook",
            status="ok",
            message="Stop hook check skipped (no git repo)",
        )

    # Look for stop hook scripts
    hook_patterns = [
        repo_root / ".agent" / "hooks",
        repo_root / ".githooks",
    ]

    hook_contents: list[str] = []
    for hook_dir in hook_patterns:
        if not hook_dir.is_dir():
            continue
        # Search recursively for stop-related scripts
        for p in hook_dir.rglob("*"):
            if p.is_file() and "stop" in p.name.lower():
                try:
                    hook_contents.append(p.read_text())
                except OSError:
                    continue

    if not hook_contents:
        return CheckResult(
            name="stop_hook",
            status="warn",
            message="No stop hook found",
            details=[
                "Stop hooks prevent premature stopping in autonomous mode.",
                "Check for .agent/hooks/*/stop.sh or .githooks/stop scripts.",
            ],
        )

    # Check for tracker CLI references across all stop-related files
    combined_content = "\n".join(hook_contents)
    tracker_commands = ["count-todos", "hash-todos", "guidance"]
    found = [cmd for cmd in tracker_commands if cmd in combined_content]

    if found:
        return CheckResult(
            name="stop_hook",
            status="ok",
            message="Stop hook references tracker CLI",
        )

    return CheckResult(
        name="stop_hook",
        status="warn",
        message="Stop hook does not reference tracker commands",
        details=[
            "Consider adding tracker integration to your stop hook:",
            "  htrac count-todos   # Count blocking items",
            "  htrac hash-todos    # Fingerprint blocking items",
            "  htrac guidance      # Generate guidance file",
        ],
    )


def _check_precommit_hook(repo_root: Path | None) -> CheckResult:
    """Check #19: Check if pre-commit hook references tracker validate."""
    if repo_root is None:
        return CheckResult(
            name="precommit_hook",
            status="ok",
            message="Pre-commit hook check skipped (no git repo)",
        )

    # Look for pre-commit hooks
    hook_paths = [
        repo_root / ".githooks" / "pre-commit",
        repo_root / ".git" / "hooks" / "pre-commit",
    ]

    hook_content = None
    for hook_path in hook_paths:
        if hook_path.is_file():
            try:
                hook_content = hook_path.read_text()
                break
            except OSError:
                continue

    if hook_content is None:
        return CheckResult(
            name="precommit_hook",
            status="warn",
            message="No pre-commit hook found",
            details=[
                "A pre-commit hook can validate tracker data on every commit.",
                "Create .githooks/pre-commit or .git/hooks/pre-commit.",
            ],
        )

    if "tracker" in hook_content and "validate" in hook_content:
        return CheckResult(
            name="precommit_hook",
            status="ok",
            message="Pre-commit hook references tracker validate",
        )

    return CheckResult(
        name="precommit_hook",
        status="warn",
        message="Pre-commit hook does not reference tracker validate",
        details=[
            "Add tracker validation to your pre-commit hook:",
            "  htrac validate || exit 1",
        ],
    )


#: The git hooks that restore journalled ops after a ref update or a checkout
#: (``git_hooks``), the order setup writes them in.
_RECOVERY_HOOKS = git_hooks.HOOK_NAMES

#: The second line of every hook file setup writes. A file carrying it is
#: setup's to rewrite; a file without it is someone else's and is never touched.
RECOVERY_HOOK_MARKER = "# installed by htrac setup: journal recovery"


def _installed_htrac() -> str | None:
    """The absolute path of the installed ``htrac`` command, or None.

    Looked for in the scripts directory of the running installation (a
    virtualenv's ``bin``, or the system's), then in the user scheme's
    (``pip install --user``). The hooks run this command and never ``python
    -m``: git runs a hook at the top of the working tree, and ``-m`` puts that
    directory first on ``sys.path``, so a ``hypergumbo_tracker`` package the
    repository holds would be imported instead of the installed one. A console
    script puts its own directory there instead.
    """
    import sysconfig

    for scripts in (
        sysconfig.get_path("scripts"),
        sysconfig.get_path("scripts", f"{os.name}_user"),
    ):
        candidate = Path(scripts) / "htrac"
        if os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def _recovery_hook_script(name: str, htrac: str | None) -> str:
    """The POSIX-sh hook ``name`` setup writes.

    It runs the installed ``htrac git-hook`` by its absolute path (``htrac``,
    from :func:`_installed_htrac`), so the hook works whatever ``PATH`` the
    program running git has, and falls back to ``htrac`` on ``PATH`` when that
    file is gone or was not found. Never ``python -m`` (see
    :func:`_installed_htrac`). Its output is discarded and it exits 0 whatever
    happens. Before starting anything, the reference-transaction hook returns
    in every state but ``committed`` (git runs it two or three times per ref
    update, and only ``committed`` comes after the working tree changed), and
    the post-checkout hook on a file checkout (flag ``0``).
    """
    lines = [
        "#!/bin/sh",
        RECOVERY_HOOK_MARKER,
        "# Puts back pending hypergumbo-tracker ops a git command dropped, from",
        "# the ops journal outside the repository. Prints nothing and never fails",
        "# the git command. `htrac setup` rewrites this file while the tracker",
        "# config's setup.install_recovery_hooks is true; delete it to remove it.",
    ]
    if name == "reference-transaction":
        lines.append('[ "$1" = committed ] || exit 0')
    else:
        lines.append('[ "$3" = 1 ] || exit 0')
    if htrac is not None:
        lines += [
            f"cmd={shlex.quote(htrac)}",
            'if [ -x "$cmd" ]; then',
            f'    "$cmd" git-hook {name} "$@" >/dev/null 2>&1',
            "elif command -v htrac >/dev/null 2>&1; then",
        ]
    else:
        lines.append("if command -v htrac >/dev/null 2>&1; then")
    lines += [
        f'    htrac git-hook {name} "$@" >/dev/null 2>&1',
        "fi",
        "exit 0",
    ]
    return "\n".join(lines) + "\n"


def _recovery_hook_line(name: str) -> str:
    """The line to add to someone else's hook ``name`` for the same effect."""
    return f'htrac git-hook {name} "$@" >/dev/null 2>&1 || true'


def _runs_recovery(text: str) -> bool:
    """True iff a hook script's text runs the tracker's journal restore."""
    if RECOVERY_HOOK_MARKER in text:
        return True
    return ("recover" in text or "git-hook" in text) and (
        "tracker" in text or "htrac" in text
    )


def _inside_git_dir(repo_root: Path, hook_dir: Path) -> bool:
    """True iff ``hook_dir`` is under the repository's (common) git directory.

    Only there is a hook this clone's alone. Anywhere else ``core.hooksPath``
    points at a directory that is shared: in the working tree it is a project
    file everyone who clones gets, and outside the repository (a global hooks
    directory) every repository using it runs it.
    """
    try:
        result = _git(repo_root, "rev-parse", "--git-common-dir", check=False)
    except OSError:  # pragma: no cover - git missing; check 1 reports it
        return False
    common = result.stdout.strip()
    if result.returncode != 0 or not common:  # pragma: no cover - checked by check 1
        return False
    return hook_dir.resolve().is_relative_to((repo_root / common).resolve())


def _install_recovery_hooks(
    repo_root: Path, hook_dir: Path,
) -> tuple[list[str], list[str]]:
    """Write the recovery hooks into ``hook_dir``; return (written, refused).

    ``written`` names each file created or rewritten, absolute. ``refused``
    holds the lines saying what was left alone and what to add instead: a hook
    file of that name that setup did not write is never modified, and nothing
    is written when ``hook_dir`` is outside the repository's git directory
    (:func:`_inside_git_dir`); there, a hook that already runs the restore
    (hypergumbo's ``.githooks``) needs nothing. A file setup wrote is
    rewritten only when its text differs (another interpreter) or it lost its
    execute bit, so a second run writes nothing.
    """
    written: list[str] = []
    refused: list[str] = []
    if not _inside_git_dir(repo_root, hook_dir):
        for name in _RECOVERY_HOOKS:
            path = hook_dir / name
            if not _runs_recovery(_read_or_empty(path)):
                refused.append(
                    f"To restore ops after git drops them, add to {path}: "
                    f"{_recovery_hook_line(name)}"
                )
        if refused:
            refused.insert(0, (
                f"core.hooksPath puts git's hooks in {hook_dir}, outside this "
                "repository's git directory, where a hook is shared (a project "
                "file, or every repository's): htrac setup writes none there."
            ))
        return written, refused
    htrac = _installed_htrac()
    for name in _RECOVERY_HOOKS:
        path = hook_dir / name
        script = _recovery_hook_script(name, htrac)
        if path.exists() or path.is_symlink():
            # A symlink is never ours: writing it would rewrite its target.
            text = _read_or_empty(path)
            if path.is_symlink() or RECOVERY_HOOK_MARKER not in text:
                if not _runs_recovery(text):
                    where = (
                        ", before anything that reads stdin"
                        if name == "reference-transaction" else ""
                    )
                    refused.append(
                        f"Left {path} alone (htrac setup did not write it). "
                        f"To restore ops from it, add{where}: "
                        f"{_recovery_hook_line(name)}"
                    )
                continue
            if text == script and os.access(path, os.X_OK):
                continue
        hook_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(script)
        path.chmod(0o755)
        written.append(str(path))
    return written, refused


def _read_or_empty(path: Path) -> str:
    try:
        return path.read_text()
    except (OSError, UnicodeDecodeError):
        return ""


def _check_recovery_hooks(
    repo_root: Path | None, config: TrackerConfig,
) -> CheckResult:
    """Check #19c: say whether pending ops are restored automatically.

    Every op is mirrored to the out-of-repo journal (``journal.py``), but only
    a git hook puts journalled ops back after a ``git reset --hard`` or
    ``git checkout``. When the config's ``setup.install_recovery_hooks`` is
    true, setup first writes the ``reference-transaction`` and
    ``post-checkout`` hooks (:func:`_install_recovery_hooks`; never over a
    hook it did not write, never outside the repository's git directory) and
    names every file it wrote. A hook counts when a script of either name in
    the directory git runs hooks from (``git rev-parse --git-path hooks``:
    ``core.hooksPath`` when set, else ``.git/hooks``) runs the tracker's
    restore (``htrac git-hook``, or ``recover``). A script anywhere else never
    runs, so it does not count.
    Said either way, in a line of its own, because silence would read as
    "fine": without the hooks the user must run ``htrac reconcile``. No hook
    fires for ``git clean`` or ``git stash``, so that advice stands with them.
    The result is ``fixed`` when a file was written and ``warn`` when the
    config asked for hooks that could not all be written.
    """
    if repo_root is None:
        return CheckResult(
            name="recovery_hooks",
            status="ok",
            message="Recovery hook check skipped (no git repo)",
        )

    from hypergumbo_tracker import journal

    hook_dir = _hooks_dir(repo_root)
    written: list[str] = []
    refused: list[str] = []
    if config.install_recovery_hooks:
        written, refused = _install_recovery_hooks(repo_root, hook_dir)
    found = []
    for name in _RECOVERY_HOOKS:
        hook = hook_dir / name
        if _runs_recovery(_read_or_empty(hook)):
            found.append(str(
                hook.relative_to(repo_root) if hook.is_relative_to(repo_root)
                else hook
            ))
    journal_dir = journal.journal_root(config.state_dir) / journal._repo_id(
        repo_root.resolve()
    )
    where = f"Pending ops are mirrored to the journal at {journal_dir}"
    wrote = [f"Wrote {path}" for path in written]
    if found:
        return CheckResult(
            name="recovery_hooks",
            status="warn" if refused else ("fixed" if written else "ok"),
            message=f"Automatic recovery: installed ({', '.join(found)})",
            details=[
                *wrote, *refused, where,
                "No hook fires for git clean or git stash: run "
                "`htrac reconcile` after them.",
            ],
        )
    how = (
        [] if config.install_recovery_hooks else [
            "To have htrac setup install the hooks, set "
            "setup.install_recovery_hooks: true in the tracker config.",
        ]
    )
    return CheckResult(
        name="recovery_hooks",
        status="warn",
        message=(
            "Automatic recovery: not installed; run `htrac reconcile` after "
            "git reset --hard, git checkout, git clean or git stash"
        ),
        details=[
            *refused, where + "; `htrac reconcile` restores them from it.", *how,
        ],
    )


def _hooks_dir(repo_root: Path) -> Path:
    """The directory git runs ``repo_root``'s hooks from.

    Asked of git (``rev-parse --git-path hooks``), which applies
    ``core.hooksPath`` from every config level and the worktree's git
    directory. When git cannot answer, ``.git/hooks``.
    """
    try:
        result = _git(repo_root, "rev-parse", "--git-path", "hooks", check=False)
    except OSError:  # pragma: no cover - git missing; check 1 reports it
        return repo_root / ".git" / "hooks"
    path = result.stdout.strip()
    if result.returncode != 0 or not path:
        return repo_root / ".git" / "hooks"
    return repo_root / path


def _check_hooks_path(repo_root: Path | None) -> CheckResult:
    """Check #19b: Verify git core.hooksPath points to .githooks.

    When a .githooks/ directory exists in the repo root, git needs
    ``core.hooksPath=.githooks`` to use project-local hooks (including
    the post-checkout/post-merge permission repair hooks for two-user
    setups). Auto-fixes if writable.
    """
    if repo_root is None:
        return CheckResult(
            name="hooks_path",
            status="ok",
            message="Hooks path check skipped (no git repo)",
        )

    githooks_dir = repo_root / ".githooks"
    if not githooks_dir.is_dir():
        return CheckResult(
            name="hooks_path",
            status="ok",
            message="No .githooks/ directory (hooks path check N/A)",
        )

    # Check current core.hooksPath setting
    try:
        result = subprocess.run(  # nosec B603, B607
            ["git", "config", "--get", "core.hooksPath"],  # noqa: S607
            capture_output=True, text=True, cwd=str(repo_root),
            timeout=5,
        )
        current = result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return CheckResult(
            name="hooks_path",
            status="warn",
            message="Could not read git config core.hooksPath",
        )

    if current == ".githooks":
        return CheckResult(
            name="hooks_path",
            status="ok",
            message="core.hooksPath is set to .githooks",
        )

    # Try to auto-fix
    try:
        fix = subprocess.run(  # nosec B603, B607
            ["git", "config", "core.hooksPath", ".githooks"],  # noqa: S607
            capture_output=True, text=True, cwd=str(repo_root),
            timeout=5,
        )
        if fix.returncode == 0:
            return CheckResult(
                name="hooks_path",
                status="fixed",
                message="Set core.hooksPath=.githooks",
            )
    except (OSError, subprocess.TimeoutExpired):
        pass

    # Auto-fix failed — advise manual fix
    return CheckResult(
        name="hooks_path",
        status="warn",
        message="core.hooksPath is not set to .githooks",
        details=[
            "Fix with: git config core.hooksPath .githooks",
            "Or globally: git config --global core.hooksPath .githooks",
        ],
    )


def _check_autonomous_mode(repo_root: Path | None) -> CheckResult:
    """Check #20: Cross-check autonomous mode config and loop sentinel.

    Verifies that AUTONOMOUS_MODE.txt (if present) has a recognized value
    and that the .agent/LOOP sentinel is consistent with the mode setting.
    Active autonomous modes (TRUE, BROAD, DEEP) without a LOOP sentinel
    mean the agent won't actually loop. A LOOP sentinel with OFF mode is
    also inconsistent.
    """
    if repo_root is None:
        return CheckResult(
            name="autonomous_mode",
            status="ok",
            message="Autonomous mode check skipped (no git repo)",
        )

    mode_file = repo_root / "AUTONOMOUS_MODE.txt"
    if not mode_file.exists():
        return CheckResult(
            name="autonomous_mode",
            status="ok",
            message="Autonomous mode not configured (no AUTONOMOUS_MODE.txt)",
        )

    mode = mode_file.read_text().strip().upper()
    known_modes = {"OFF", "TRUE", "BROAD", "DEEP"}
    agent_dir = repo_root / ".agent"
    has_sentinel = (agent_dir / "LOOP").exists()

    if mode not in known_modes:
        return CheckResult(
            name="autonomous_mode",
            status="warn",
            message=f"Unrecognized autonomous mode: '{mode}'",
            details=[f"Expected one of: {', '.join(sorted(known_modes))}"],
        )

    if mode == "OFF":
        if has_sentinel:
            return CheckResult(
                name="autonomous_mode",
                status="warn",
                message="Inconsistent: mode is OFF but .agent/LOOP sentinel exists",
                details=[
                    "The LOOP sentinel will be ignored since mode is OFF.",
                    "Remove .agent/LOOP or change mode to BROAD/DEEP.",
                ],
            )
        return CheckResult(
            name="autonomous_mode",
            status="ok",
            message="Autonomous mode: OFF",
        )

    # Active mode (TRUE, BROAD, DEEP)
    if not has_sentinel:
        return CheckResult(
            name="autonomous_mode",
            status="warn",
            message=f"Mode is {mode} but no .agent/LOOP sentinel found",
            details=[
                "Without the LOOP sentinel, the agent won't actually loop.",
                "Create it with: touch .agent/LOOP",
            ],
        )

    return CheckResult(
        name="autonomous_mode",
        status="ok",
        message=f"Autonomous mode: {mode} (LOOP sentinel present)",
    )


def _check_reflection_state(
    repo_root: Path | None, config: TrackerConfig,
) -> CheckResult:
    """Check #21: Validate stop hook state file schema and freshness.

    Reads stop_hook_state.json (written only by the stop hook; history:
    INV-jofaf) from this clone's guidance directory (``user_state``), so a
    repository on the per-user state directory never reads another
    repository's state.
    Parses the file, checks that it has the expected keys, validates the
    timestamp, and warns if the reflection is unreasonably stale (>7 days).
    Advisory only.
    """
    if repo_root is None:
        return CheckResult(
            name="reflection_state",
            status="ok",
            message="Reflection state check skipped (no git repo)",
        )

    state_file = user_state.guidance_dir(
        config.state_dir, config.guidance_dir, repo_root,
    ) / user_state.REFLECTION_STATE_FILENAME
    if not state_file.exists():
        return CheckResult(
            name="reflection_state",
            status="ok",
            message="No reflection state file (stop_hook_state.json)",
        )

    try:
        raw = json.loads(state_file.read_text())
    except (json.JSONDecodeError, ValueError):
        return CheckResult(
            name="reflection_state",
            status="warn",
            message=f"{state_file.name}: invalid JSON",
            details=["The file exists but cannot be parsed."],
        )
    except OSError:
        return CheckResult(
            name="reflection_state",
            status="warn",
            message=f"{state_file.name}: permission denied",
            details=[
                "The file exists but cannot be read (likely owned by another user).",
                "Fix: ensure both users share a group with read access to .agent/",
            ],
        )

    if not isinstance(raw, dict):
        return CheckResult(
            name="reflection_state",
            status="warn",
            message=f"{state_file.name}: not a JSON object",
        )

    # `current_branch` is the canonical key.
    missing: set[str] = set()
    if "last_completed_utc" not in raw:
        missing.add("last_completed_utc")
    if "current_branch" not in raw:
        missing.add("current_branch")
    if missing:
        return CheckResult(
            name="reflection_state",
            status="warn",
            message=f"{state_file.name}: missing key(s): {sorted(missing)}",
        )

    # Validate timestamp
    ts_str = raw["last_completed_utc"]
    try:
        ts = datetime.datetime.strptime(ts_str, "%Y-%m-%dT%H:%M:%SZ")
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    except (ValueError, TypeError):
        return CheckResult(
            name="reflection_state",
            status="warn",
            message=f"{state_file.name}: unparseable timestamp",
            details=[f"Value: {ts_str!r}", "Expected ISO format: YYYY-MM-DDTHH:MM:SSZ"],
        )

    # Check freshness
    age = datetime.datetime.now(tz=datetime.timezone.utc) - ts
    if age.days > 7:
        return CheckResult(
            name="reflection_state",
            status="warn",
            message=f"Reflection state is stale ({age.days} days old)",
            details=[
                "The reflection loop may not be running.",
                f"Last reflection: {ts_str}",
            ],
        )

    return CheckResult(
        name="reflection_state",
        status="ok",
        message="Reflection state is valid and recent",
    )


def _check_sync_prerequisites(
    root: Path, repo_root: Path | None, config: TrackerConfig,
) -> CheckResult:
    """Check #22: Verify prerequisites for ``htrac sync``.

    Advisory check (status is ``ok`` or ``warn``, never ``error``) since
    sync is an optional workflow.  Verifies:
    1. The sync remote (the config's ``sync.remote``) exists.
    2. The token sync presents to the remote's forge is present in ``.env``
       or the environment: a variable the config's ``sync.github_token_env``
       lists for github, ``FORGEJO_TOKEN`` for forgejo. Its ``.env`` parser and
       messages are sync's own, so the check and sync cannot disagree. With
       no such remote, either token satisfies this half. A remote that is no
       forge and merges what is pushed to it (sync's
       ``merges_what_is_pushed``) needs none.
    3. Git identity configured (``user.name``, ``user.email``).
    """
    if repo_root is None:
        return CheckResult(
            name="sync_prerequisites",
            status="ok",
            message="Sync prerequisites check skipped (no git repo)",
        )

    problems: list[str] = []
    origin_url = ""

    # 1. The sync remote
    remote = config.sync_remote
    try:
        remote_result = subprocess.run(  # noqa: S603  # nosec B603, B607
            ["git", "remote", "get-url", "--", remote],  # noqa: S607
            capture_output=True,
            text=True,
            cwd=str(repo_root),
            check=False,
        )
        if remote_result.returncode != 0:
            problems.append(f"No remote '{remote}' configured")
        else:
            origin_url = remote_result.stdout.strip()
    except FileNotFoundError:  # pragma: no cover — git always available in CI
        problems.append("git not found")

    # 2. The token for the sync remote's forge
    env_vars = _load_env(repo_root)
    names = config.sync_github_token_env
    api_base = api_base_from_url(origin_url) if origin_url else ""
    # A remote that is no forge and merges what is pushed to it takes no token.
    by_push = bool(origin_url) and not api_base and shows_push_refs(
        repo_root, remote,
    )
    if origin_url and not api_base and not by_push:
        problems.append(f"Could not parse a forge API URL from remote '{remote}'")
    if api_base:
        backend = forge_backend(api_base)
        if not forge_token(backend, env_vars, names):
            problems.append(missing_forge_token_message(backend, names))
    elif by_push:
        pass
    elif not (
        forge_token("github", env_vars, names)
        or forge_token("forgejo", env_vars, names)
    ):
        problems.append(no_forge_token_message(names))

    # 3. Git identity
    if not problems or "git not found" not in problems:
        try:
            name_result = subprocess.run(  # nosec B603, B607
                ["git", "config", "user.name"],  # noqa: S607
                capture_output=True,
                text=True,
                cwd=str(repo_root),
                check=False,
            )
            email_result = subprocess.run(  # nosec B603, B607
                ["git", "config", "user.email"],  # noqa: S607
                capture_output=True,
                text=True,
                cwd=str(repo_root),
                check=False,
            )
            if not name_result.stdout.strip() or not email_result.stdout.strip():
                problems.append("Git identity not configured (user.name / user.email)")
        except FileNotFoundError:  # pragma: no cover — git always available in CI
            pass  # Already caught above

    if problems:
        return CheckResult(
            name="sync_prerequisites",
            status="warn",
            message=f"Sync prerequisites: {problems[0]}",
            details=[
                "htrac sync requires these to push tracker changes via PR.",
                *[f"  - {p}" for p in problems],
            ],
        )

    return CheckResult(
        name="sync_prerequisites",
        status="ok",
        message="Sync prerequisites met",
    )


# ---------------------------------------------------------------------------
# Top-level runner
# ---------------------------------------------------------------------------


#: The top-level keys whose ABSENCE keeps a deployment's original behaviour
#: (``models.TrackerConfig``'s docstring lists them). A config that cannot be
#: read says nothing about them, so setup takes them as absent.
_ABSENT_BEHAVIOUR_KEYS = ("default_status", "setup", "paths", "sync")

#: The built-in config with those keys left out: what setup follows when the
#: tracker's config cannot be read (statuses and kinds from the built-in
#: defaults, the absent-key behaviour for the rest).
_UNREADABLE_CONFIG = _parse_config_dict({
    key: value for key, value in _DEFAULT_CONFIG_RAW.items()
    if key not in _ABSENT_BEHAVIOUR_KEYS
})


def _loaded_config_or_defaults(root: Path) -> tuple[TrackerConfig, str | None]:
    """The config the tracker loads for ``root``, and why it could not, if not.

    The checks that write into the repository (the AGENTS.md block, among
    others) follow the config the tracker will enforce, host-protected layer
    included. When it cannot be loaded (invalid, unparseable, or a
    host-protected config not yet in place) they follow ``_UNREADABLE_CONFIG``:
    the keys added with an absent-key behaviour behave as absent, so an
    existing repository whose config breaks keeps its wrapper scripts and its
    rule check rather than switching to what a new repository gets. The second
    value is the reason, one line, which ``run_setup`` adds to checks 16 and
    17 (the two that read the ``setup`` keys); checks 19c, 21 and 22 (which
    read ``paths`` and ``sync``) say they show the absent-key defaults;
    checks 6, 7 and 10c report the config itself.
    """
    from hypergumbo_tracker.models import load_config
    from hypergumbo_tracker.protected_config import ProtectedConfigError

    try:
        return load_config(root / "tracker"), None
    except (
        ConfigValidationError, ProtectedConfigError, yaml.YAMLError, OSError,
        AttributeError, TypeError, ValueError,
    ) as exc:
        reason = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
        return _UNREADABLE_CONFIG, reason


def run_setup(
    root: Path,
    repo_root: Path | None = None,
    *,
    with_policy_template: bool = False,
) -> list[CheckResult]:
    """Run all setup checks and return results.

    Args:
        root: Path to the .agent/ directory.
        repo_root: Git repo root (for agentic infra checks). If None,
            auto-detected from root via _find_git_dir().
        with_policy_template: If True, scaffold a project-owned tracker
            status policy section when injecting the AGENTS.md block.

    Returns:
        List of CheckResult objects for all checks.
    """
    results: list[CheckResult] = []

    # Check 1: Git repo
    git_result, detected_repo_root = _check_git_repo(root)
    results.append(git_result)
    if repo_root is None:
        repo_root = detected_repo_root

    # Part 1: Core infrastructure
    results.append(_check_directory_structure(root))       # 2
    results.append(_check_gitattributes(root))             # 3
    results.append(_check_gitignore(root, repo_root))       # 4
    results.append(_check_config_template(root))           # 5
    results.append(_check_config_yaml(root, repo_root))    # 6
    results.append(_check_config_validation(root, repo_root))  # 7
    results.append(_check_config_drift(root, repo_root))   # 8
    results.append(_check_actor_resolution(root, repo_root))   # 9
    results.append(_check_config_ownership(root, repo_root))   # 10
    results.append(_check_protected_config(root, repo_root))  # 10c
    results.append(_check_config_permissions(root, repo_root))  # 10b
    results.append(_check_home_traversable(root, repo_root))  # 11
    results.append(_check_group_permissions(root, repo_root))  # 12
    results.append(_check_shared_repository(root, repo_root))  # 12b
    results.append(_check_ops_writable(root))              # 13
    results.append(_check_textconv(root, repo_root))       # 14
    results.append(_check_existing_data(root))             # 15

    # Part 2: Agentic infrastructure. Read the config only now: checks 5-6
    # have just created it in a fresh repository.
    config, unreadable = _loaded_config_or_defaults(root)
    following_config = [
        _check_tracker_wrapper(repo_root, config),             # 16
        _check_agents_md(                                      # 17
            repo_root, with_policy_template=with_policy_template, config=config,
        ),
    ]
    if unreadable is not None:
        for result in following_config:
            result.details.append(
                f"The tracker config could not be read ({unreadable}): "
                "setup.create_wrapper_scripts and "
                "setup.check_engineering_rules are taken as absent (on)."
            )
    results.extend(following_config)
    results.append(_check_stop_hook(repo_root))            # 18
    results.append(_check_precommit_hook(repo_root))       # 19
    results.append(_check_hooks_path(repo_root))           # 19b
    recovery = _check_recovery_hooks(repo_root, config)    # 19c
    results.append(recovery)
    results.append(_check_autonomous_mode(repo_root))      # 20
    following_paths = [
        recovery,
        _check_reflection_state(repo_root, config),            # 21
        _check_sync_prerequisites(root, repo_root, config),    # 22
    ]
    results.extend(following_paths[1:])
    if unreadable is not None:
        for result in following_paths:
            result.details.append(
                "(config unreadable: showing the defaults for an absent key)"
            )
    results.append(_check_install_provenance(root, repo_root))  # 23

    return results


def format_results(results: list[CheckResult]) -> tuple[str, int]:
    """Format check results for terminal output.

    Returns:
        (formatted_text, exit_code) where exit_code is 0 if no errors, 1 otherwise.
    """
    lines: list[str] = []
    separator = "-" * 47

    lines.append(separator)

    for r in results:
        tag = f"[{r.status}]"
        lines.append(f"{tag:<8}{r.message}")
        for detail in r.details:
            lines.append(f"        {detail}")

    lines.append(separator)

    # Summary
    counts: dict[str, int] = {"ok": 0, "fixed": 0, "warn": 0, "error": 0}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1

    parts: list[str] = []
    if counts["fixed"]:
        parts.append(f"{counts['fixed']} fixed")
    if counts["warn"]:
        parts.append(f"{counts['warn']} warning{'s' if counts['warn'] != 1 else ''}")
    if counts["error"]:
        parts.append(f"{counts['error']} error{'s' if counts['error'] != 1 else ''}")

    if parts:
        lines.append(f"Setup complete. {', '.join(parts)}.")
    else:
        lines.append("Setup complete. All checks passed.")

    exit_code = 1 if counts["error"] else 0
    return "\n".join(lines), exit_code


def results_to_json(results: list[CheckResult]) -> dict[str, Any]:
    """Convert check results to a JSON-serializable dict."""
    counts: dict[str, int] = {"ok": 0, "fixed": 0, "warn": 0, "error": 0}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1

    return {
        "checks": [
            {
                "name": r.name,
                "status": r.status,
                "message": r.message,
                "details": r.details,
            }
            for r in results
        ],
        "summary": counts,
    }


#: Where the human-owned, agent-unwritable install is suggested. A literal
#: ``~`` because the block is pasted into the HUMAN's shell, where it expands
#: to their home -- expanding it here would bake in the agent's.
_HUMAN_VENV = "~/.local/share/hypergumbo-tracker"

#: Where both routes of the recipe put the person's ``htrac``: pipx links its
#: commands there, and the other route makes the same link.
_HUMAN_HTRAC = "~/.local/bin/htrac"


def _sanitize_remote(url: str) -> str:
    """Strip any embedded ``user:password@`` from a remote URL.

    Remotes routinely carry a token inline (this repo's dormant mirror does),
    and this string is printed for a human to paste and quite possibly share.
    """
    return re.sub(r"//[^/@]*@", "//", url)


#: Hosts a person's account can install from with no account of its own there.
_PUBLIC_FORGES = frozenset({"github.com", "gitlab.com"})


def _git_lines(repo_root: Path, *args: str) -> list[str]:
    """The output lines of a ``git`` query, or none when it fails."""
    try:
        out = subprocess.run(  # noqa: S603  # nosec B603, B607
            ["git", "-C", str(repo_root), *args],  # noqa: S607
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):  # pragma: no cover - env dependent
        return []
    return out.stdout.split() if out.returncode == 0 else []


def _git_https_url(repo_root: Path) -> str | None:
    """The https URL of the first remote on a public forge (``origin`` first),
    suitable for ``pip install git+``, or None. ``origin`` can be a
    self-hosted repository, which pip cannot read."""
    remotes = sorted(_git_lines(repo_root, "remote"), key=lambda name: (name != "origin", name))
    for remote in remotes:
        for line in _git_lines(repo_root, "remote", "get-url", remote):
            parts = re.match(r"^(?:\w+://)?(?:\w+@)?([^:/]+)[:/](.+?)(?:\.git)?$", _sanitize_remote(line))
            if parts and parts[1] in _PUBLIC_FORGES:
                return f"https://{parts[1]}/{parts[2]}"
    return None


def _head_sha(repo_root: Path) -> str | None:
    return next(iter(_git_lines(repo_root, "rev-parse", "HEAD")), None)


def _human_install_lines(repo_root: Path | None, pkg_dir: Path) -> list[str]:
    """The one-time block that gives the human an install the agent cannot write.

    Deliberately NOT a script: a helper the agent wrote, which the human then
    runs as themselves, reintroduces exactly the dependency being removed. The
    output is a handful of standard ``venv``/``pip`` commands the reader can
    check by eye.

    The pin is the whole mechanism -- an agent cannot make a reviewed SHA
    contain different bytes -- so the SHA is printed as a SUGGESTION to be
    verified on the forge, never as an instruction to trust this output.
    """
    lines = [
        "# ── One-time: install the tracker under YOUR account ───",
        "# Commands reserved to a person (init, lock, stealth, reconcile-reset,",
        "# fork-setup, configure, setup) decide in CODE what a person's authority",
        "# means. Run them from the agent's venv and that code is the agent's",
        "# to rewrite. This install is non-editable and lives under your home.",
    ]
    # From git only where the checkout develops the tracker: any other
    # repository's address would install that repository.
    source = "hypergumbo-tracker"
    project = pkg_dir.resolve().parents[1]
    url = None
    if (repo_root is not None and (project / "pyproject.toml").is_file()
            and project.is_relative_to(repo_root.resolve())):
        url = _git_https_url(repo_root)
    if url is not None and repo_root is not None:
        sha = _head_sha(repo_root)
        source = f"git+{url}@<REVIEWED-SHA>#subdirectory={project.relative_to(repo_root.resolve())}"
        lines.append("#")
        lines.append("# Replace <REVIEWED-SHA> with a commit you have reviewed ON THE")
        lines.append("# FORGE. Pinning is what protects you here: the agent cannot make")
        lines.append("# a given SHA contain different bytes. Do not take the SHA below")
        lines.append("# on trust -- it is printed by code the agent can edit.")
        if sha is not None:
            lines.append(f"#   this checkout's HEAD right now: {sha}")
    lines += [
        "",
        "# Either with pipx:",
        f'pipx install --force "{source}"',
        "",
        "# or without it:",
        f"python3 -m venv {_HUMAN_VENV}",
        f"{_HUMAN_VENV}/bin/pip install --upgrade pip",
        f'{_HUMAN_VENV}/bin/pip install "{source}"',
        "mkdir -p ~/.local/bin",
        f"ln -sfn {_HUMAN_VENV}/bin/htrac {_HUMAN_HTRAC}",
    ]
    lines.append("")
    return lines


def generate_human_shim(root: Path) -> str:
    """Generate a copy-paste command block for the human user's terminal.

    Detects the repo path, venv location, and shared group (if two-user
    setup is active) to produce a ready-to-run sequence of commands for
    the human user. This is printed when the setup wizard is run as the
    agent user and they decline to continue.

    The shim covers four scenarios:
    1. Installing the tracker under the human's own account
    2. Running setup as the human user, from THAT install
    3. Fixing group permissions (if two-user setup detected)
    4. Ongoing TUI access from the human terminal

    Every invocation it prints is an absolute path into the human's own copy;
    the agent's venv is never mentioned. Telling the human to ``source`` the
    agent's virtualenv would have them run person-authority commands out of an
    agent-writable install (history: INV-hivog).
    """
    # Find repo root (git root or parent of .agent/)
    repo_root = root.parent.resolve()
    git_dir = _find_git_dir(repo_root)
    if git_dir is not None:
        repo_root = git_dir.parent

    # Detect shared group from .ops directories
    group_name: str | None = None
    current_primary_gid = pwd.getpwuid(os.getuid()).pw_gid
    for ops_dir in [root / "tracker" / ".ops", root / "tracker-workspace" / ".ops"]:
        if ops_dir.exists():
            dir_gid = ops_dir.stat().st_gid
            if dir_gid != current_primary_gid:
                try:
                    group_name = grp.getgrgid(dir_gid).gr_name
                except KeyError:
                    pass
                break

    # Detect if home dir needs traversal (repo under agent's home)
    agent_home = Path.home()
    needs_traversal = str(repo_root).startswith(str(agent_home))

    lines: list[str] = []
    lines.append("# ── Paste into a terminal of the person's account ─────")

    if needs_traversal:
        lines.append(f"sudo chmod o+rx {agent_home}")

    lines.append("")

    import hypergumbo_tracker

    pkg_dir = Path(hypergumbo_tracker.__file__).resolve().parent
    lines.extend(_human_install_lines(repo_root, pkg_dir))

    lines.append("# ── Run setup from YOUR copy, by absolute path ─────────")
    lines.append("# It offers to remember this tracker, so that htrac finds it from")
    lines.append("# any directory that has none of its own.")
    lines.append(f"cd {repo_root}")
    lines.append(f"{_HUMAN_HTRAC} setup")
    lines.append("")

    # If two-user group setup is active or should be set up
    if group_name:
        lines.append("# ── Fix group permissions (after setup) ────────────────")
        lines.append(
            f"sudo chgrp -R {group_name} {repo_root / '.agent' / 'tracker'}"
            f" {repo_root / '.agent' / 'tracker-workspace'}"
        )
        lines.append(
            f"sudo chmod -R g+rws {repo_root / '.agent' / 'tracker' / '.ops'}"
            f" {repo_root / '.agent' / 'tracker-workspace'}"
            f" {repo_root / '.agent' / 'tracker-workspace' / '.ops'}"
            f" {repo_root / '.agent' / 'tracker-workspace' / 'stealth'}"
        )
        # .git/ needs group-write too for htrac sync (branch create, commit)
        git_dir = repo_root / ".git"
        if git_dir.is_dir():
            lines.append(f"sudo chgrp -R {group_name} {git_dir}")
            lines.append(f"sudo chmod -R g+w {git_dir}")
            lines.append(
                f"sudo find {git_dir} -type d -exec chmod g+s {{}} +"
            )
        lines.append(f"newgrp {group_name}")
        lines.append("")

    lines.append("# ── Quick TUI access (anytime) ─────────────────────────")
    lines.append(f"{_HUMAN_HTRAC} --tracker-root {root.resolve()} tui")

    return "\n".join(lines)
