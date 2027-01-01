# SPDX-License-Identifier: MPL-2.0
"""CLI entry points for hypergumbo-tracker.

Provides the full argparse CLI for tracker operations and the git textconv
driver for rendering .ops files as readable text.

Entry points:
- main(): Primary CLI with 47 top-level subcommands, grouped by what they
  touch:

  - **Items:** add, update, delete, show, list, ready, log, discuss, deps,
    batch
  - **Field and item locking:** lock, unlock, freeze, unfreeze
  - **Tier movement:** promote, demote, stealth, unstealth
  - **Messages:** check-messages, delete-msg, undelete-msg, edit-msg-text
  - **Tags:** tags (with describe / deprecate / rename subcommands)
  - **Edit mode:** edit-mode (on / off / status) — opens, closes or inspects
    the person-only, time-boxed window that authorizes the message ops above
    (WI-zonur)
  - **Integrity and recovery:** validate, repair-drift, cache-rebuild,
    reconcile-reset, reconcile (flush pending ops, fast-forward, restore the
    journal), recover (deprecated: the journal-only part of reconcile),
    git-hook (what the recovery git hooks run; see git_hooks.py)
  - **Signed ops (ADR-0066):** signing (adopt), keys (init / setup / certify
    / renew / revoke / audit; see keys.py), verify (check every op's
    signature against the anchors)
  - **Sync and setup:** sync, init, setup, fork-setup, migrate
  - **Surfaces:** tui, serve, textconv
  - **Agent governance:** count-todos, hash-todos, guidance
  - **Analysis:** clusters (predicted clusters of open items; see clusters.py),
    priority-trend (SVG scatterplot of the open items' mean priority per day;
    see priority_trend.py)
- textconv_main(): Git textconv driver that reads an ops file and outputs
  one-line-per-field compiled state.

Design rationale:
- Single TrackerSet instance created at startup, shared across subcommands.
- --json global flag for machine-readable output.
- --tracker-root global option defaults to .agent/ (nearest ancestor).
- Exit codes: 0 = success, 1 = user error, 2 = internal error.
- TUI subcommand launches Textual app (requires textual optional dep).
- Auto-sync lives here: after a successful command in _MUTATION_COMMANDS (or
  a ``tags`` editorial verb), main() calls _maybe_auto_sync(). It syncs once
  pending ops reach the threshold (``TRACKER_AUTO_SYNC_THRESHOLD``, default
  80; zero or less turns it off) and a sync remote is configured, waits while
  the pull-request gate file
  .git/PR_PENDING exists (hypergumbo's auto-pr writes it), and stops retrying after failures via a
  .git/TRACKER_SYNC_FAILED circuit breaker. --no-auto-sync disables it;
  ``tui`` runs its own sync only when it changed data.

See ADR-0013 for the full design specification.
"""

from __future__ import annotations

import argparse
import datetime
import functools
import json
import os
import subprocess  # nosec B404 — needed for `screen -Q` query
import sys
import time
from pathlib import Path
from typing import Any

from hypergumbo_tracker.clusters import (
    DEFAULT_K, DEFAULT_SHARED, compute_clusters, id_pattern_for,
)
from hypergumbo_tracker.priority_trend import (
    DEFAULT_OUT as PRIORITY_TREND_DEFAULT_OUT,
    priority_trend,
    render_csv,
    render_svg,
    rounded_mean,
)
from hypergumbo_tracker import user_state
from hypergumbo_tracker.read_state import (
    Reader,
    acknowledge,
    current_reader,
    read_state_path,
)
from hypergumbo_tracker.authority import agent_patterns_for, is_person, resolve_actor
from hypergumbo_tracker.models import (
    author_label,
    status_label,
    CompiledItem,
    ConfigValidationError,
    DiscussionEntry,
    Tier,
    TrackerConfig,
    load_config,
    ref_name_problem,
)
from hypergumbo_tracker.signing import SigningError
from hypergumbo_tracker.store import (
    AmbiguousPrefixError,
    CorruptFileError,
    EditModeNotActiveError,
    FrozenItemError,
    PersonAuthorityError,
    ItemExistsError,
    ItemNotFoundError,
    LockedFieldError,
    _parse_ops_file,
    compile_ops,
)
from hypergumbo_tracker.trackerset import (
    TierMovementError,
    TrackerSet,
)


# ---------------------------------------------------------------------------
# Exit codes
# ---------------------------------------------------------------------------

EXIT_SUCCESS = 0
EXIT_USER_ERROR = 1
EXIT_INTERNAL_ERROR = 2


# ---------------------------------------------------------------------------
# Auto-sync constants
# ---------------------------------------------------------------------------

_MUTATION_COMMANDS: frozenset[str] = frozenset({
    "add", "update", "discuss", "lock", "unlock",
    "freeze", "unfreeze", "repair-drift",
    "promote", "demote", "stealth", "unstealth",
    "delete", "reconcile-reset", "fork-setup",
    "batch",
    # Edit-mode message ops (WI-zonur)
    "edit-mode", "delete-msg", "undelete-msg", "edit-msg-text",
})
# Note: "tui" is NOT here — it handles auto-sync internally,
# only when it actually mutated data (see _cmd_tui).


# ---------------------------------------------------------------------------
# Cache directory discovery
# ---------------------------------------------------------------------------


def _get_cache_dir(tracker_root: Path) -> Path | None:
    """Derive the XDG-based cache directory for tracker SQLite caches.

    If ``TRACKER_CACHE_DIR`` is set, returns that path directly — useful when
    the default cache directory is on a network filesystem where SQLite
    locking is unreliable (e.g., NFS).

    Otherwise uses $XDG_CACHE_HOME (default ~/.cache) + repo fingerprint to
    create a unique cache directory per repository. Returns None if the repo
    fingerprint cannot be computed (e.g. not in a git repo).
    """
    # TRACKER_CACHE_DIR overrides everything — use as-is
    override = os.environ.get("TRACKER_CACHE_DIR")
    if override:
        return Path(override)

    from hypergumbo_tracker.cache import Cache
    from hypergumbo_tracker.store import _find_git_dir

    git_dir = _find_git_dir(tracker_root)
    if git_dir is None:
        return None

    fingerprint = Cache.repo_fingerprint(git_dir)
    if fingerprint == "no-git":
        return None

    xdg_cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return xdg_cache / "hypergumbo-tracker" / fingerprint


# ---------------------------------------------------------------------------
# Tracker root discovery
# ---------------------------------------------------------------------------


def _locate_tracker_root(start: Path | None = None) -> Path | None:
    """The first .agent/ directory walking up from start (or cwd), or None.

    Says nothing: :func:`_find_tracker_root` reports the absence for commands
    that need a tracker, and ``setup`` (which creates one) reports its own.
    """
    current = start or Path.cwd()
    while True:
        candidate = current / ".agent"
        if candidate.is_dir():
            return candidate
        parent = current.parent
        if parent == current:
            return None
        current = parent


#: Commands that make a tracker, or that git runs in the repository at hand:
#: the saved default tracker is not for them.
_HERE_ONLY = frozenset({"init", "setup", "migrate", "git-hook", "textconv"})


def _use_default_root(args: argparse.Namespace) -> None:
    """Outside any checkout, take the tracker this account saved
    (``default_root``), as if it had been given with ``--tracker-root``."""
    if args.tracker_root or args.command in _HERE_ONLY or _locate_tracker_root() is not None:
        return
    from hypergumbo_tracker.default_root import DefaultRootError, saved

    try:
        root = saved()
    except DefaultRootError as e:
        print(f"error: {e}", file=sys.stderr)
        raise SystemExit(EXIT_USER_ERROR) from e
    if root is not None:
        args.tracker_root = str(root)


@functools.lru_cache(maxsize=None)
def _say_when_behind(root: Path) -> None:
    """Say once that this copy is older than the checkout's tracker."""
    from hypergumbo_tracker.default_root import behind

    notice = behind(root)
    if notice is not None:
        print(notice, file=sys.stderr)


def _offer_default_root(root: Path) -> None:
    """Ask the person running ``setup`` whether ``htrac`` should use this
    tracker outside any checkout. Asks nothing when it already does."""
    from hypergumbo_tracker.default_root import DefaultRootError, save, saved

    try:
        now = saved()
    except DefaultRootError as e:
        now = None
        print(f"note: {e}", file=sys.stderr)
    if now == root.resolve():
        return
    instead = f" (now: {now})" if now else ""
    try:
        answer = input(
            f"Use this tracker when you run htrac outside any checkout{instead}? [Y/n] "
        ).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return
    if answer in ("", "y", "yes"):
        try:
            print(f"Saved in {save(root)}.")
        except (DefaultRootError, OSError) as e:
            print(f"error: not saved: {e}", file=sys.stderr)


def _find_tracker_root(start: Path | None = None) -> Path:
    """Find the .agent/ directory by walking up from start (or cwd).

    Returns the first .agent/ directory found. Raises SystemExit(1) if
    no tracker root is found.
    """
    found = _locate_tracker_root(start)
    if found is not None:
        return found
    print(
        "error: no .agent/ directory found. Run 'init' first, or, for a tracker in "
        "another directory, run 'htrac setup' there once and let it save the place.",
        file=sys.stderr,
    )
    raise SystemExit(EXIT_USER_ERROR)


# ---------------------------------------------------------------------------
# Output formatting
# ---------------------------------------------------------------------------


def _format_item_short(item: CompiledItem, idx: int | None = None) -> str:
    """Format item as a short one-line summary."""
    parts: list[str] = []
    if idx is not None:
        parts.append(f"{idx + 1:>2}")
    tier_label = f"[{item.tier.value}]" if item.tier else ""
    parts.append(f"{item.id}  {item.status:<12} P{item.priority}  {tier_label:<12} {item.title}")
    return "  ".join(parts)


def _status_text(status: str) -> str:
    """A status in ``show``: the stored name first, because it is the value a
    reader types and what scripts match (``status: [a-z_]+``), then the text
    to read where it differs (ADR-0067: ``needs_human_review (needs a
    person's review)``)."""
    label = status_label(status)
    return status if label == status else f"{status} ({label})"


def _format_item_full(
    item: CompiledItem,
    *,
    include_deleted: bool = False,
    include_history: bool = False,
) -> str:
    """Format item as a detailed multi-line display.

    Discussion rendering (WI-zonur):
    - By default, tombstoned discussion entries are suppressed; a one-line
      `(not shown: N deleted messages)` footer appears when N > 0.
    - `include_deleted=True` renders tombstones with a `[DELETED]` marker.
    - `include_history=True` adds an `edit-history:` line for each entry that
      has prior text revisions, oldest first.
    """
    lines: list[str] = []
    lines.append(f"{item.id}  {item.title}")
    lines.append(f"  status: {_status_text(item.status)}  priority: P{item.priority}  "
                 f"tags: [{', '.join(item.tags)}]")
    lines.append(f"  parent: {item.parent or 'null'}  "
                 f"isbefore: [{', '.join(item.isbefore)}]  "
                 f"pr_ref: {item.pr_ref or 'null'}")
    if item.fields:
        for k, v in item.fields.items():
            lines.append(f"  fields.{k}: {v}")
    if item.description:
        lines.append(f"  description: {item.description}")
    rendered_entries = [
        e for e in item.discussion
        if include_deleted or not e.is_tombstoned
    ]
    hidden = sum(
        1 for e in item.discussion
        if e.is_tombstoned and not include_deleted
    )
    if rendered_entries or hidden:
        lines.append(f"  discussion: ({len(rendered_entries)} entries)")
        for entry in rendered_entries:
            prefix = "[summary] " if entry.is_summary else ""
            tomb = "[DELETED] " if entry.is_tombstoned else ""
            lines.append(
                f"    {tomb}[{entry.at}] {author_label(entry.by, entry.actor, entry.principal)}: "
                f"{prefix}{entry.message}",
            )
            if include_history and entry.edit_history:
                for prior in entry.edit_history:
                    lines.append(f"      edit-history: {prior}")
        if hidden > 0:
            lines.append(f"  (not shown: {hidden} deleted messages)")
    else:
        lines.append("  discussion: (none)")
    if item.locked_fields:
        lines.append(f"  locked: [{', '.join(sorted(item.locked_fields))}]")
    if item.duplicate_of:
        lines.append(f"  duplicate_of: [{', '.join(item.duplicate_of)}]")
    if item.not_duplicate_of:
        lines.append(f"  not_duplicate_of: [{', '.join(item.not_duplicate_of)}]")
    tier_str = item.tier.value if item.tier else "unknown"
    lines.append(f"  tier: {tier_str}  created: {item.created_at}  "
                 f"updated: {item.updated_at}")
    if item.frozen:
        lines.append("  *** FROZEN ***")
    if item.cross_tier_conflict:
        lines.append("  *** CROSS-TIER CONFLICT ***")
    if item.rejected_ops:
        lines.append(
            f"  *** {len(item.rejected_ops)} OP(S) FAILED THEIR SIGNATURE "
            "(ADR-0066; htrac validate lists them) ***"
        )
        for r in item.rejected_ops:
            lines.append(
                f"    {r['op']} by {r['actor']} at {r['at']} (nonce {r['nonce']}): {r['reason']}"
            )
    return "\n".join(lines)


def _item_to_dict(
    item: CompiledItem,
    *,
    include_deleted: bool = False,
    include_history: bool = False,
) -> dict[str, Any]:
    """Convert CompiledItem to a JSON-serializable dict.

    Tombstoned messages are excluded by default (WI-zonur); pass
    `include_deleted=True` to include them. Each entry's `nonce` and
    `is_tombstoned` always serialize so downstream consumers can identify
    targets. `edit_history` only serializes when `include_history=True`.
    """
    discussion_entries = [
        d for d in item.discussion
        if include_deleted or not d.is_tombstoned
    ]
    hidden = sum(
        1 for d in item.discussion
        if d.is_tombstoned and not include_deleted
    )
    discussion_payload = []
    for d in discussion_entries:
        entry: dict[str, Any] = {
            "by": d.by, "actor": d.actor, "for": d.principal or None,
            "at": d.at, "message": d.message, "is_summary": d.is_summary,
            "nonce": d.nonce, "is_tombstoned": d.is_tombstoned,
        }
        if include_history:
            entry["edit_history"] = list(d.edit_history)
        discussion_payload.append(entry)
    result: dict[str, Any] = {
        "id": item.id,
        "kind": item.kind,
        "title": item.title,
        "status": item.status,
        "priority": item.priority,
        "parent": item.parent,
        "tags": item.tags,
        "isbefore": item.isbefore,
        "duplicate_of": item.duplicate_of,
        "not_duplicate_of": item.not_duplicate_of,
        "pr_ref": item.pr_ref,
        "description": item.description,
        "fields": item.fields,
        "locked_fields": sorted(item.locked_fields),
        "discussion": discussion_payload,
        "frozen": item.frozen,
        "tier": item.tier.value if item.tier else None,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "cross_tier_conflict": item.cross_tier_conflict,
        "rejected_ops": item.rejected_ops,
    }
    if hidden > 0:
        result["hidden_deleted"] = hidden
    return result


# ---------------------------------------------------------------------------
# Subcommand handlers
# ---------------------------------------------------------------------------


def _cmd_show(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'show' subcommand."""
    item = ts.get(args.item_id)
    include_deleted = getattr(args, "include_deleted", False)
    include_history = getattr(args, "include_history", False)
    if args.json:
        print(json.dumps(
            _item_to_dict(
                item,
                include_deleted=include_deleted,
                include_history=include_history,
            ),
            indent=2,
        ))
    else:
        print(_format_item_full(
            item,
            include_deleted=include_deleted,
            include_history=include_history,
        ))
    _acknowledge_if_person(ts, [item])
    return EXIT_SUCCESS


def _acknowledge_if_person(ts: TrackerSet, items: list[CompiledItem]) -> None:
    """A person who has been shown a thread has read it; an agent has read
    one only when it replies (owner ruling, 2026-12-13), so viewing cannot
    clear an agent's reply-first cycle. A failure to save is not the
    command's failure: the thread then stays unread, the safe side."""
    by, _ = resolve_actor(ts.config.agent_usernames)
    if not is_person(by):
        return
    try:
        acknowledge(read_state_path(ts._tracker_root), items)
    except OSError:
        pass


_OPEN_STATUSES = [
    "todo_hard", "todo_soft", "violated", "pending_validation",
    "needs_human_review",
]


def _cmd_list(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'list' subcommand."""
    tier = None
    if hasattr(args, "tier") and args.tier:
        tier = Tier(args.tier)

    # Resolve status filter: --open expands to the five open statuses,
    # --status is repeatable and merged with --open if both given.
    status_filter = getattr(args, "status", None)
    if getattr(args, "open_filter", False):
        if status_filter:
            status_filter = list(set(status_filter + _OPEN_STATUSES))
        else:
            status_filter = list(_OPEN_STATUSES)

    items = ts.list_items(
        status=status_filter,
        kind=getattr(args, "kind", None),
        tag=getattr(args, "tag", None),
        tier=tier,
    )
    limit = getattr(args, "limit", None)
    if limit:
        items = items[:limit]
    if args.json:
        print(json.dumps([_item_to_dict(i) for i in items], indent=2))
    else:
        if not items:
            print("(no items)")
        else:
            for idx, item in enumerate(items):
                print(_format_item_short(item, idx))
    return EXIT_SUCCESS


def _cmd_ready(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'ready' subcommand."""
    items = ts.ready()
    limit = getattr(args, "limit", None)
    if limit:
        items = items[:limit]

    # Items with messages from a person unread to this account (any status)
    unread_items = _collect_unread_messages(ts)

    if args.json:
        result: dict[str, Any] = {
            "ready": [_item_to_dict(i) for i in items],
        }
        if unread_items:
            result["items_with_unread_messages"] = [
                {"id": item.id, "title": item.title, "status": item.status,
                 "priority": item.priority, "unread_count": count}
                for item, count in unread_items
            ]
        print(json.dumps(result, indent=2))
    else:
        if not items:
            print("(no ready items)")
        else:
            for idx, item in enumerate(items):
                print(_format_item_short(item, idx))
        if unread_items:
            print()
            print(f"--- {len(unread_items)} item(s) with unread message(s) from a person ---")
            for item, count in unread_items:
                print(f"  {item.id}  [{item.status}]  {item.title}  "
                      f"({count} unread)")
            print()
            print("  View:  htrac show <ID>")
            print("  Reply: htrac discuss <ID> \"your reply\"")
    return EXIT_SUCCESS


def _reader(ts: TrackerSet) -> Reader:
    """The account running this command, as a reader (``read_state``)."""
    return current_reader(ts)


def _before_first_unread(
    item: CompiledItem, unread: list[DiscussionEntry], n: int = 3,
) -> list[DiscussionEntry]:
    """The *n* entries before the first unread one: the context a reply
    needs. Unread entries need not be the trailing ones (another reader's
    messages may follow them), so the cut is by position, not count."""
    first = next(i for i, e in enumerate(item.discussion) if e is unread[0])
    return item.discussion[:first][-n:]


def _collect_unread_messages(
    ts: TrackerSet,
) -> list[tuple[CompiledItem, int]]:
    """Items holding messages from a person unread to the account running
    this command (``read_state``), across the tiers the config's scope
    covers, as (item, unread_count) sorted by priority then ID.
    """
    tiers_to_check: list[Tier]
    if ts.config.scope == "workspace":
        tiers_to_check = [Tier.WORKSPACE, Tier.STEALTH]
    else:
        tiers_to_check = list(Tier)

    reader = _reader(ts)
    results: list[tuple[CompiledItem, int]] = []
    for t in tiers_to_check:
        store = ts._tier_stores[t]
        for item in store._compile_all():
            msgs = reader.unread(item)
            if msgs:
                results.append((item, len(msgs)))

    results.sort(key=lambda r: (r[0].priority, r[0].id))
    return results


def _cmd_log(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'log' subcommand — print raw ops."""
    full_id, store, _ = ts._resolve_id(args.item_id)
    path = store.item_path(full_id)
    if not path.exists():
        print(f"error: item not found: {args.item_id}", file=sys.stderr)
        return EXIT_USER_ERROR
    print(path.read_text(), end="")
    return EXIT_SUCCESS


def _resolve_ref(
    ts: TrackerSet,
    raw: str,
    field_name: str,
    *,
    writer_tier: Tier | None = None,
) -> str:
    """Resolve a short ID prefix to its full proquint ID.

    Used for --parent, --isbefore, --add-duplicate-of, etc. to ensure
    that references stored in ops files are always full IDs, not
    short prefixes that would fail cross-file validation.

    When ``writer_tier`` is supplied, the target's tier is checked
    against the writer's tier per the cross-tier resolution rule (WI-sohot):
    canonical and workspace items may not point at stealth-tier items,
    because stealth is gitignored and CI cannot resolve the reference.
    Stealth items may reference any tier.
    """
    try:
        full_id, _store, target_tier = ts._resolve_id(raw)
    except (ItemNotFoundError, AmbiguousPrefixError) as exc:
        print(
            f"error: cannot resolve {field_name} '{raw}': {exc}",
            file=sys.stderr,
        )
        raise
    if (
        writer_tier is not None
        and writer_tier != Tier.STEALTH
        and target_tier == Tier.STEALTH
    ):
        print(
            f"error: {field_name} '{raw}' resolves to stealth-tier item "
            f"{full_id} but the writing item is in tier '{writer_tier.value}'. "
            f"Stealth items are gitignored; CI cannot resolve cross-tier "
            f"references from canonical/workspace into stealth. "
            f"Either move the writing item to stealth (`htrac stealth ...`) "
            f"or move the target out of stealth (`htrac unstealth ...`).",
            file=sys.stderr,
        )
        raise ItemNotFoundError(
            f"cross-tier reference rejected: {field_name} '{raw}' → "
            f"stealth target {full_id} from {writer_tier.value} writer"
        )
    return full_id


def _resolve_description(args: argparse.Namespace) -> str | None:
    """Resolve description from --description, --description-file, or --description-stdin.

    Exactly one source may be specified. Returns None if none given.
    Prints an error and returns the sentinel ``_DESC_ERROR`` on conflict.
    """
    sources = []
    if getattr(args, "description", None):
        sources.append("--description")
    if getattr(args, "description_file", None):
        sources.append("--description-file")
    if getattr(args, "description_stdin", False):
        sources.append("--description-stdin")

    if len(sources) > 1:
        print(
            f"error: only one of {', '.join(sources)} may be specified",
            file=sys.stderr,
        )
        return _DESC_ERROR

    if getattr(args, "description_file", None):
        path = Path(args.description_file)
        if not path.exists():
            print(f"error: file not found: {path}", file=sys.stderr)
            return _DESC_ERROR
        return path.read_text().rstrip("\n")

    if getattr(args, "description_stdin", False):
        return sys.stdin.read().rstrip("\n")

    return getattr(args, "description", None)


# Sentinel for description resolution errors
_DESC_ERROR = object()


def _cmd_add(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'add' subcommand."""
    tier = Tier(args.tier) if args.tier else Tier.WORKSPACE

    kwargs: dict[str, Any] = {}
    if args.status:
        kwargs["status"] = args.status
    if args.priority is not None:
        kwargs["priority"] = args.priority
    if args.parent:
        kwargs["parent"] = _resolve_ref(ts, args.parent, "--parent", writer_tier=tier)
    if args.tag:
        kwargs["tags"] = args.tag
        # Surface deprecation warnings before the mutation runs so the
        # signal lands even if the user is grepping stderr — see
        # ``_warn_deprecated_tags`` for the rationale (non-blocking,
        # mirrors ``deprecated_statuses`` for kind statuses).
        _warn_deprecated_tags(ts._tracker_root, args.tag)
    if args.isbefore:
        kwargs["isbefore"] = [
            _resolve_ref(ts, b, "--isbefore", writer_tier=tier)
            for b in args.isbefore
        ]
    desc = _resolve_description(args)
    if desc is _DESC_ERROR:
        return EXIT_USER_ERROR
    if desc:
        kwargs["description"] = desc
    if args.pr_ref:
        kwargs["pr_ref"] = args.pr_ref
    # Parse --field key=value pairs
    if args.field:
        fields: dict[str, Any] = {}
        for kv in args.field:
            if "=" not in kv:
                print(f"error: --field must be key=value, got {kv!r}", file=sys.stderr)
                return EXIT_USER_ERROR
            k, v = kv.split("=", 1)
            fields[k] = v
        kwargs["fields"] = fields

    if getattr(args, "force_field_key", False):
        kwargs["force_field_key"] = True
    item_id = ts.add(kind=args.kind, title=args.title, tier=tier, **kwargs)
    # Catalog maintenance: stamp last_used (and seed created_on for first
    # sight) on every tag this op affixed. Failure mode this guards
    # against: if we don't update last_used here, the catalog drifts from
    # reality and the inactive-vs-active classification becomes
    # meaningless.
    if args.tag:
        from hypergumbo_tracker import tag_catalog
        tag_catalog.touch_tags(ts._tracker_root, args.tag)
    if args.json:
        print(json.dumps({"id": item_id}))
    else:
        print(item_id)
    return EXIT_SUCCESS


def _short_id(item_id: str) -> str:
    """Return a short display form of a proquint item ID.

    Keeps prefix + first word: 'WI-mamuh-puduz-...' → 'WI-mamuh'.
    """
    parts = item_id.split("-")
    if len(parts) >= 2:
        return f"{parts[0]}-{parts[1]}"
    return item_id


def _item_label(ts: TrackerSet, item_id: str) -> str:
    """Return 'SHORT_ID (title)' for an item, or just the ID if lookup fails."""
    try:
        item = ts.get(item_id)
        return f"{_short_id(item_id)} ({item.title})"
    except Exception:  # pragma: no cover
        return _short_id(item_id)


def _describe_changes(
    old: "CompiledItem", new: "CompiledItem", ts: TrackerSet,
) -> list[str]:
    """Compare old and new item state, returning human-readable change lines.

    Each line describes one mutation in natural language. For relationship
    changes, includes item titles to make directionality unambiguous.
    """
    changes: list[str] = []

    # Status change
    if old.status != new.status:
        changes.append(f"status: {old.status} → {new.status}")

    # Priority change
    if old.priority != new.priority:
        changes.append(f"priority: P{old.priority} → P{new.priority}")

    # Title change
    if old.title != new.title:
        changes.append(f"title: {old.title!r} → {new.title!r}")

    # Parent change
    if old.parent != new.parent:
        if new.parent:
            changes.append(
                f"parent: now child of {_item_label(ts, new.parent)}"
            )
        else:
            changes.append("parent: removed")

    # PR ref change
    if old.pr_ref != new.pr_ref:
        if new.pr_ref:
            changes.append(f"pr_ref: {new.pr_ref}")
        else:
            changes.append("pr_ref: removed")

    # Tags
    old_tags = set(old.tags)
    new_tags = set(new.tags)
    added_tags = new_tags - old_tags
    removed_tags = old_tags - new_tags
    if added_tags:
        changes.append(f"tags: +{', +'.join(sorted(added_tags))}")
    if removed_tags:
        changes.append(f"tags: -{', -'.join(sorted(removed_tags))}")

    # Isbefore links (blocking relationships)
    old_isbefore = set(old.isbefore)
    new_isbefore = set(new.isbefore)
    for bid in new_isbefore - old_isbefore:
        label = _item_label(ts, bid)
        changes.append(
            f"isbefore: {_short_id(new.id)} now blocks {label}"
        )
    for bid in old_isbefore - new_isbefore:
        label = _item_label(ts, bid)
        changes.append(
            f"isbefore: {_short_id(new.id)} no longer blocks {label}"
        )

    # Duplicate-of links
    old_dup = set(old.duplicate_of)
    new_dup = set(new.duplicate_of)
    for did in new_dup - old_dup:
        changes.append(f"duplicate_of: +{_item_label(ts, did)}")
    for did in old_dup - new_dup:
        changes.append(f"duplicate_of: removed {_item_label(ts, did)}")

    # Not-duplicate-of links
    old_ndup = set(old.not_duplicate_of)
    new_ndup = set(new.not_duplicate_of)
    for nid in new_ndup - old_ndup:
        changes.append(f"not_duplicate_of: +{_item_label(ts, nid)}")
    for nid in old_ndup - new_ndup:
        changes.append(f"not_duplicate_of: removed {_item_label(ts, nid)}")

    # Custom fields
    if old.fields != new.fields:
        for k in set(list(old.fields) + list(new.fields)):
            ov = old.fields.get(k)
            nv = new.fields.get(k)
            if ov != nv:
                if nv is not None:
                    changes.append(f"fields.{k}: {nv}")
                else:
                    changes.append(f"fields.{k}: removed")

    return changes


def _changes_to_dict(changes: list[str]) -> list[dict[str, str]]:
    """Convert change lines to structured dicts for JSON output."""
    result = []
    for line in changes:
        if ": " in line:
            field, detail = line.split(": ", 1)
            result.append({"field": field, "detail": detail})
        else:
            result.append({"field": "unknown", "detail": line})
    return result


def _cmd_update(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'update' subcommand."""
    set_fields: dict[str, Any] = {}
    add_fields: dict[str, list[Any]] = {}
    remove_fields: dict[str, list[Any]] = {}

    # Writer's tier is the tier of the item being updated. Used to enforce
    # cross-tier reference rules at write time (WI-sohot).
    try:
        _, _, writer_tier = ts._resolve_id(args.item_id)
    except (ItemNotFoundError, AmbiguousPrefixError):
        writer_tier = None

    if args.status:
        set_fields["status"] = args.status
    if args.priority is not None:
        set_fields["priority"] = args.priority
    if args.title:
        set_fields["title"] = args.title
    if args.parent:
        set_fields["parent"] = _resolve_ref(
            ts, args.parent, "--parent", writer_tier=writer_tier,
        )
    if args.pr_ref:
        set_fields["pr_ref"] = args.pr_ref
    desc = _resolve_description(args)
    if desc is _DESC_ERROR:
        return EXIT_USER_ERROR
    if desc:
        set_fields["description"] = desc

    if args.add_tag:
        add_fields["tags"] = args.add_tag
        # Surface deprecation warnings before the mutation runs, same
        # rationale as in _cmd_add. Removal of a deprecated tag is fine
        # and never warns — the warning is a "don't apply this" signal,
        # not a "don't touch this" signal.
        _warn_deprecated_tags(ts._tracker_root, args.add_tag)
    if args.remove_tag:
        remove_fields["tags"] = args.remove_tag
    if args.add_isbefore:
        add_fields["isbefore"] = [
            _resolve_ref(ts, b, "--add-isbefore", writer_tier=writer_tier)
            for b in args.add_isbefore
        ]
    if args.remove_isbefore:
        # Remove operations don't need write-time tier enforcement: removing a
        # ref can only narrow the dependency set, never create a cross-tier
        # reference.
        remove_fields["isbefore"] = [
            _resolve_ref(ts, b, "--remove-isbefore") for b in args.remove_isbefore
        ]
    if args.add_duplicate_of:
        add_fields["duplicate_of"] = [
            _resolve_ref(ts, d, "--add-duplicate-of", writer_tier=writer_tier)
            for d in args.add_duplicate_of
        ]
    if args.remove_duplicate_of:
        remove_fields["duplicate_of"] = [
            _resolve_ref(ts, d, "--remove-duplicate-of")
            for d in args.remove_duplicate_of
        ]
    if args.add_not_duplicate_of:
        add_fields["not_duplicate_of"] = [
            _resolve_ref(ts, d, "--add-not-duplicate-of", writer_tier=writer_tier)
            for d in args.add_not_duplicate_of
        ]
    if args.remove_not_duplicate_of:
        remove_fields["not_duplicate_of"] = [
            _resolve_ref(ts, d, "--remove-not-duplicate-of")
            for d in args.remove_not_duplicate_of
        ]

    if args.field:
        fields_dict: dict[str, Any] = {}
        for kv in args.field:
            if "=" not in kv:
                print(f"error: --field must be key=value, got {kv!r}", file=sys.stderr)
                return EXIT_USER_ERROR
            k, v = kv.split("=", 1)
            fields_dict[k] = v
        set_fields["fields"] = fields_dict

    # Partial field updates: --add-field merges per-key, --remove-field
    # sets key to None (compile_ops deletes None-valued field keys).
    if getattr(args, "add_field", None) or getattr(args, "remove_field", None):
        if "fields" in set_fields:
            print(
                "error: --field and --add-field/--remove-field are mutually exclusive",
                file=sys.stderr,
            )
            return EXIT_USER_ERROR
        partial_fields: dict[str, Any] = {}
        if getattr(args, "add_field", None):
            for kv in args.add_field:
                if "=" not in kv:
                    print(f"error: --add-field must be key=value, got {kv!r}", file=sys.stderr)
                    return EXIT_USER_ERROR
                k, v = kv.split("=", 1)
                partial_fields[k] = v
        if getattr(args, "remove_field", None):
            for k in args.remove_field:
                partial_fields[k] = None
        set_fields["fields"] = partial_fields

    # Capture old state for verbose confirmation
    has_direct_mutations = bool(set_fields or add_fields or remove_fields)
    old_item = ts.get(args.item_id)

    if has_direct_mutations:
        ts.update(
            args.item_id,
            set_fields=set_fields or None,
            add_fields=add_fields or None,
            remove_fields=remove_fields or None,
            force_field_key=getattr(args, "force_field_key", False),
        )

    # Catalog maintenance: stamp last_used on every tag this op
    # touched (added or removed). Same failure-mode reasoning as in
    # _cmd_add — the catalog drifts silently if we skip this.
    touched_tags: list[str] = []
    if args.add_tag:
        touched_tags.extend(args.add_tag)
    if args.remove_tag:
        touched_tags.extend(args.remove_tag)
    if touched_tags:
        from hypergumbo_tracker import tag_catalog
        tag_catalog.touch_tags(ts._tracker_root, touched_tags)

    # --note is shorthand for a follow-up discuss call
    if args.note:
        _warn_unread_messages(args.item_id, ts)
        ts.discuss(args.item_id, message=args.note)

    # Compute and display changes for the primary item
    new_item = ts.get(args.item_id)
    changes = _describe_changes(old_item, new_item, ts)

    # Handle --add-blocked-by / --remove-blocked-by (inverse isbefore links)
    # These modify OTHER items, not the primary target. The writer of the
    # update is the BLOCKER (the one gaining an isbefore entry), so the
    # cross-tier check resolves blocker_tier vs target_tier.
    blocked_by_changes: list[str] = []
    target_full_id, _, target_tier = ts._resolve_id(args.item_id)

    if getattr(args, "add_blocked_by", None):
        for ref in args.add_blocked_by:
            blocker_id, _, blocker_tier = ts._resolve_id(ref)
            if (
                blocker_tier != Tier.STEALTH
                and target_tier == Tier.STEALTH
            ):
                print(
                    f"error: --add-blocked-by '{ref}' would make "
                    f"{_short_id(blocker_id)} (tier {blocker_tier.value}) "
                    f"block stealth-tier {_short_id(target_full_id)}; "
                    f"CI cannot resolve the cross-tier reference.",
                    file=sys.stderr,
                )
                raise ItemNotFoundError(
                    f"cross-tier --add-blocked-by rejected: "
                    f"{blocker_tier.value} blocker → stealth target"
                )
            ts.update(
                blocker_id,
                add_fields={"isbefore": [target_full_id]},
            )
            blocked_by_changes.append(
                f"blocked-by: {_item_label(ts, blocker_id)} now blocks "
                f"{_short_id(target_full_id)}"
            )

    if getattr(args, "remove_blocked_by", None):
        for ref in args.remove_blocked_by:
            blocker_id = _resolve_ref(ts, ref, "--remove-blocked-by")
            ts.update(
                blocker_id,
                remove_fields={"isbefore": [target_full_id]},
            )
            blocked_by_changes.append(
                f"blocked-by: {_item_label(ts, blocker_id)} no longer blocks "
                f"{_short_id(target_full_id)}"
            )

    all_changes = changes + blocked_by_changes

    if args.json:
        result: dict[str, Any] = {"ok": True}
        if all_changes:
            result["changes"] = _changes_to_dict(all_changes)
        print(json.dumps(result))
    else:
        if all_changes:
            print(f"updated {_short_id(args.item_id)}: {'; '.join(all_changes)}")
        else:
            print("updated")
    return EXIT_SUCCESS


def _warn_unread_messages(item_id: str, ts: TrackerSet) -> bool:
    """Print the messages from a person unread to this account, if any.

    Unread per reader (``read_state``): after this account's own last
    message or acknowledgement, and written by someone else. Prints them and
    the transcript before them so the reply can be written from the thread.

    Returns True if there were any.
    """
    try:
        item = ts.get(item_id)
    except (ItemNotFoundError, AmbiguousPrefixError):
        return False  # Item resolution will fail properly in the caller
    unread = _reader(ts).unread(item)
    if not unread:
        return False

    prior = _before_first_unread(item, unread, n=len(item.discussion))

    print()
    print(
        "Your addition to the Activity/Discussion for this item "
        "comes after an unread message from a person:"
    )
    for entry in unread:
        print(f"  [{entry.at}] {entry.actor}: {entry.message}")
    if prior:
        print()
        print(
            "For context, here is the full Activity/Discussion "
            "transcript preceding that latest unread message:"
        )
        for entry in prior:
            prefix = "(summary) " if entry.is_summary else ""
            print(f"  [{entry.at}] {author_label(entry.by, entry.actor, entry.principal)}: {prefix}{entry.message}")
    print()
    # argparse with an `nargs="?"` positional + optional flag rejects
    # `--ack-thread "<msg>"` (flag before positional), so show the working
    # order: message first, then `--ack-thread` (WI-foril).
    print(
        "To proceed, re-run with --ack-thread to confirm you have "
        "read the thread:\n"
        f"  tracker discuss {item_id} \"<your reply>\" --ack-thread"
    )
    return True
    print()


def _cmd_discuss(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'discuss' subcommand.

    When called with no message (and no --clear/--summarize), prints
    the discussion thread instead of appending an empty entry.
    """
    # View mode: no message and no mutator flags → print thread
    if not args.message and not args.clear and args.summarize is None:
        item = ts.get(args.item_id)
        discussion = item.discussion or []
        if args.json:
            from dataclasses import asdict
            print(json.dumps(
                [asdict(d) if hasattr(d, "__dataclass_fields__") else d for d in discussion],
                indent=2,
            ))
        elif not discussion:
            print(f"{item.id} — {item.title}")
            print("Discussion: (no entries)")
        else:
            print(f"{item.id} — {item.title}")
            print(f"Discussion ({len(discussion)} entries):")
            for i, entry in enumerate(discussion, 1):
                if hasattr(entry, "at"):
                    print(f"\n  [{i}] {entry.at}  {author_label(entry.by, entry.actor, entry.principal)}")
                    for line in entry.message.splitlines():
                        print(f"      {line}")
                elif isinstance(entry, dict):  # pragma: no cover
                    print(f"\n  [{i}] {entry.get('at', '')}  {entry.get('by', '')}")
                    for line in entry.get("message", "").splitlines():
                        print(f"      {line}")
                else:
                    print(f"\n  [{i}] {entry}")  # pragma: no cover
        return EXIT_SUCCESS

    # Gate on messages from a person unread to this agent: require
    # --ack-thread to proceed. The gate is the agent's (it must read a
    # person's messages before replying); a person posting is never gated
    # (WI-lodap). Posting moves the poster's own position, so the reply
    # itself is the acknowledgement (read_state).
    poster, _ = resolve_actor(ts.config.agent_usernames)
    if not is_person(poster) and not args.clear and args.summarize is None:
        has_unread = _warn_unread_messages(args.item_id, ts)
        if has_unread and not args.ack_thread:
            return EXIT_USER_ERROR

    if args.clear:
        ts.discuss(args.item_id, message="", clear=True)
    elif args.summarize is not None:
        ts.discuss(args.item_id, message=args.summarize, summarize=True)
    else:
        ts.discuss(args.item_id, message=args.message)

    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("discussed")
    return EXIT_SUCCESS


def _cmd_deps(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'deps' subcommand — show dependency graph for an item.

    Shows: parent, children, items this blocks (isbefore), and items that
    block this (items with this item in their isbefore list).
    """
    item = ts.get(args.item_id)
    full_id = item.id

    # Find children (items whose parent == this item)
    children = ts.children(full_id)

    # Find items this blocks (this item's isbefore list)
    blocks: list[CompiledItem] = []
    for bid in item.isbefore:
        try:
            blocks.append(ts.get(bid))
        except ItemNotFoundError:  # pragma: no cover — dangling reference
            pass

    # Find items that block this (other items with this item in their isbefore)
    blocked_by: list[CompiledItem] = []
    all_items = ts.list_items()
    for other in all_items:
        if full_id in other.isbefore and other.id != full_id:
            blocked_by.append(other)

    if args.json:
        result: dict[str, Any] = {
            "id": full_id,
            "title": item.title,
            "status": item.status,
        }
        if item.parent:
            try:
                parent = ts.get(item.parent)
                result["parent"] = {"id": parent.id, "title": parent.title}
            except ItemNotFoundError:  # pragma: no cover — dangling parent ref
                result["parent"] = {"id": item.parent, "title": "?"}
        if children:
            result["children"] = [
                {"id": c.id, "title": c.title, "status": c.status}
                for c in children
            ]
        if blocks:
            result["blocks"] = [
                {"id": b.id, "title": b.title, "status": b.status}
                for b in blocks
            ]
        if blocked_by:
            result["blocked_by"] = [
                {"id": b.id, "title": b.title, "status": b.status}
                for b in blocked_by
            ]
        print(json.dumps(result))
    else:
        # Text output: tree-like display
        print(f"{_short_id(full_id)}  {item.title}  [{item.status}]")

        if item.parent:
            try:
                parent = ts.get(item.parent)
                print(f"  parent: {_short_id(parent.id)} ({parent.title})")
            except ItemNotFoundError:  # pragma: no cover — dangling parent ref
                print(f"  parent: {_short_id(item.parent)} (?)")

        if children:
            print(f"  children ({len(children)}):")
            for c in children:
                print(f"    {_short_id(c.id)}  {c.title}  [{c.status}]")

        if blocks:
            print(f"  blocks ({len(blocks)}):")
            for b in blocks:
                print(f"    → {_short_id(b.id)}  {b.title}  [{b.status}]")

        if blocked_by:
            print(f"  blocked by ({len(blocked_by)}):")
            for b in blocked_by:
                print(f"    ← {_short_id(b.id)}  {b.title}  [{b.status}]")

    return EXIT_SUCCESS


def _cmd_lock(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'lock' subcommand."""
    ts.lock(args.item_id, args.fields)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("locked")
    return EXIT_SUCCESS


def _cmd_unlock(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'unlock' subcommand."""
    ts.unlock(args.item_id, args.fields)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("unlocked")
    return EXIT_SUCCESS


# ---------------------------------------------------------------------------
# Edit-mode + per-message ops (WI-zonur)
# ---------------------------------------------------------------------------


def _parse_ttl_value(text: str) -> int:
    """Parse a TTL value like '30m', '1h', '600s', or '600' into seconds.

    Bounds enforcement (max 60 min, min 1 second) lives in Store.edit_mode_on,
    not here — this helper only converts the surface form.
    """
    s = text.strip().lower()
    if not s:
        raise ValueError("ttl is empty")
    if s.endswith("s"):
        return int(s[:-1])
    if s.endswith("m"):
        return int(s[:-1]) * 60
    if s.endswith("h"):
        return int(s[:-1]) * 3600
    return int(s)


def _cmd_edit_mode(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'edit-mode' subcommand (on / off / status). On/off are reserved to a person."""
    action = args.edit_mode_action
    if action == "on":
        ttl = _parse_ttl_value(args.ttl) if args.ttl else 1800
        ts.edit_mode_on(ttl_seconds=ttl, cap_max=args.cap_max)
        if args.json:
            print(json.dumps({"ok": True, "ttl_seconds": ttl, "cap_max": args.cap_max}))
        else:
            print(f"edit-mode ON  (ttl={ttl}s, cap={args.cap_max})")
        return EXIT_SUCCESS
    if action == "off":
        ts.edit_mode_off()
        if args.json:
            print(json.dumps({"ok": True}))
        else:
            print("edit-mode OFF")
        return EXIT_SUCCESS
    # status
    status = ts.edit_mode_status()
    if args.json:
        print(json.dumps(status))
    elif status["on"]:
        print(
            f"edit-mode ON  remaining={status['remaining_s']}s  "
            f"ops_used={status['ops_used']}/{status['cap_max']}",
        )
    else:
        print("edit-mode OFF")
    return EXIT_SUCCESS


def _cmd_delete_msg(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'delete-msg' subcommand (agent-issuable when window is open)."""
    ts.delete_msg(args.item_id, args.target_nonce, args.reason)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print(f"deleted message {args.target_nonce} on {args.item_id}")
    return EXIT_SUCCESS


def _cmd_undelete_msg(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'undelete-msg' subcommand (agent-issuable when window is open)."""
    ts.undelete_msg(args.item_id, args.target_nonce, args.reason)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print(f"undeleted message {args.target_nonce} on {args.item_id}")
    return EXIT_SUCCESS


def _cmd_edit_msg_text(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'edit-msg-text' subcommand (agent-issuable when window is open)."""
    ts.edit_msg_text(args.item_id, args.target_nonce, args.new_text, args.reason)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print(f"edited message {args.target_nonce} on {args.item_id}")
    return EXIT_SUCCESS


def _cmd_freeze(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'freeze' subcommand."""
    ts.freeze(args.item_id)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("frozen")
    return EXIT_SUCCESS


def _cmd_unfreeze(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'unfreeze' subcommand."""
    ts.unfreeze(args.item_id)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("unfrozen")
    return EXIT_SUCCESS


def _cmd_repair_drift(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'repair-drift' subcommand."""
    ts.repair_drift(args.item_id)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("drift repaired")
    return EXIT_SUCCESS


def _cmd_promote(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'promote' subcommand."""
    ts.promote(args.item_id)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("promoted")
    return EXIT_SUCCESS


def _cmd_demote(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'demote' subcommand."""
    ts.demote(args.item_id)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("demoted")
    return EXIT_SUCCESS


def _cmd_stealth(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'stealth' subcommand."""
    ts.stealth_item(args.item_id)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("stealthed")
    return EXIT_SUCCESS


def _cmd_unstealth(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'unstealth' subcommand."""
    ts.unstealth_item(args.item_id)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("unstealthed")
    return EXIT_SUCCESS


def _cmd_delete(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'delete' subcommand — set item status to deleted (person only).

    Also sweeps dangling isbefore references (INV-vudit), in two cleanup
    actions:

    1. The deleted item's own ``isbefore`` list is cleared — once the
       item is deleted those references are dead weight that
       pollutes ``tracker show <deleted-item>`` and any tooling that
       walks .ops history.
    2. Every other item across every tier that has the deleted ID in
       its ``isbefore`` list has that reference removed. Otherwise
       ``tracker show <Y>`` / ``tracker deps <Y>`` display a deleted
       blocker and any future tooling that doesn't filter on
       ``resolved_statuses`` treats the deleted ID as a real
       dependency.

    Resolve the canonical ID before the inbound sweep so the lookup
    works whether the caller passed a prefix, alias, or full ID.
    """
    # Resolve to the canonical ID up-front: the inbound sweep below
    # has to match the literal string stored in other items' isbefore
    # lists, and ``ts.update`` is the only thing that knows how to
    # turn a prefix/alias into the full ID.
    full_id, _store, _t = ts._resolve_id(args.item_id)

    # Find any item across any tier whose isbefore contains full_id.
    # Walk every tier explicitly (not just the default scope) since
    # the dangling reference can live in any tier.
    inbound_holders: list[str] = []
    for tier in Tier:
        for item in ts.list_items(tier=tier):
            if full_id in item.isbefore:
                inbound_holders.append(item.id)

    # Clear the deleted item's own isbefore list at the same time as
    # the status flip so the entire transition lands as one
    # set_fields op.
    target_item = next(
        (i for i in ts.list_items() if i.id == full_id), None,
    )
    set_fields: dict[str, Any] = {"status": "deleted"}
    if target_item is not None and target_item.isbefore:
        set_fields["isbefore"] = []
    ts.update(full_id, set_fields=set_fields)

    # Sweep inbound references. Each holder gets one remove_fields op
    # touching only its isbefore list. The auto-sync threshold
    # batches these into the same window as the delete itself unless
    # the run independently crosses the line limit.
    for holder_id in inbound_holders:
        ts.update(holder_id, remove_fields={"isbefore": [full_id]})

    if args.json:
        print(json.dumps({
            "ok": True,
            "inbound_isbefore_cleared": len(inbound_holders),
        }))
    else:
        print("deleted")
        if inbound_holders:
            n = len(inbound_holders)
            ref_word = "reference" if n == 1 else "references"
            print(f"Cleared {n} inbound isbefore {ref_word}.")
    return EXIT_SUCCESS


def _cmd_signing(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'signing adopt': a person vouches for ops (ADR-0066 decisions
    6 and 9).

    Writes a manifest of payload digests, signed with the person's key under
    the manifest namespace, to ``.agent/tracker/manifests/``; a listed op is
    then applied whatever its signature. Without ``--digests`` it lists every
    op in every tier with no signature of an accepted scheme: the ops written
    before signing, which stay readable, while an unsigned op written after
    the manifest does not, and a signed op whose signature fails is not swept
    in. With ``--digests FILE`` (written by root's ``htrac keys revoke``, the
    ops of a revoked certificate that verified until then) it lists exactly
    those of the file the repository holds. Reserved to a person: it says
    what it is about to sign before it asks the key (decision 10), and the
    manifest is a file to commit like any other.
    """
    import datetime as _dt

    from hypergumbo_tracker.signing import (
        parse_sig,
        payload_digest,
        user_signing_key,
        write_manifest,
    )

    by, actor = resolve_actor(ts.config.agent_usernames)
    if not is_person(by):
        print(f"error: signing adopt requires a person; {actor} is an agent account",
              file=sys.stderr)
        return EXIT_USER_ERROR
    key = user_signing_key()
    if key is None:
        print("error: this account has no signing key (signing.key in the user's "
              "settings; htrac keys setup makes one)", file=sys.stderr)
        return EXIT_USER_ERROR
    wanted: set[str] | None = None
    if args.digests:
        try:
            wanted = set(Path(args.digests).read_text().split())
        except OSError as e:
            print(f"error: cannot read {args.digests}: {e}", file=sys.stderr)
            return EXIT_USER_ERROR
    accepted = set(ts.config.signing_accepted)
    digests: list[str] = []
    items: dict[str, int] = {}
    for t in Tier:
        store = ts._tier_stores[t]
        for path in store._list_item_files():
            item_id = store._id_from_filename(path)
            for op in _parse_ops_file(path):
                digest = payload_digest(item_id, op)
                if wanted is None:
                    if any(s in accepted for s, _ in parse_sig(op.get("sig"))):
                        continue
                elif digest not in wanted:
                    continue
                digests.append(digest)
                items[item_id] = items.get(item_id, 0) + 1
    at = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if wanted is None:
        what = (f"every op the repository holds at {at} with no signature of an "
                "accepted scheme")
    else:
        what = (f"the ops {args.digests} lists that the repository holds "
                f"({len(wanted) - len(set(digests))} of the file's are not here)")
    print(f"Signing as person:{actor} a manifest of {len(digests)} op(s) in "
          f"{len(items)} item(s): {what}. A listed op is applied whatever its "
          "signature.")
    for item_id, count in sorted(items.items()):
        print(f"  {item_id}: {count} op(s)")
    path = write_manifest(ts._tracker_root / "tracker", actor, at, digests, key)
    print(f"Wrote {path} and {path.name}.sig; commit both.")
    return EXIT_SUCCESS


def _cmd_keys(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'keys': the signing-key wizard (ADR-0066 decision 11).

    ``init`` runs as the account whose key it is; ``audit`` reports, as any
    account, what that account can see. The others are root's: they
    build a plan (``keys.Step``) from what is on the host, and run it only as
    root on a root-safe install after showing it and asking (``--yes`` skips
    the question); otherwise, and with ``--print``, they print it as a script
    to review and run as root. The mechanics, and why root reads an
    account's key as that account, are in the ``keys`` module docstring.
    """
    import datetime as _dt
    import pwd

    from hypergumbo_tracker import keys as k
    from hypergumbo_tracker.authority import _repo_root_for_config_dir

    tracker_dir = ts._tracker_root / "tracker"
    repo_root = _repo_root_for_config_dir(tracker_dir)
    if repo_root is None:
        print("error: htrac keys needs the tracker to be in a git repository", file=sys.stderr)
        return EXIT_USER_ERROR
    if args.keys_action == "init":
        for line in k.init(
            repo_root, account=pwd.getpwuid(os.geteuid()).pw_name, home=Path.home(),
            key=Path(args.key).expanduser() if args.key else None, rotate=args.rotate,
        ):
            print(line)
        return EXIT_SUCCESS

    directory = k.protected_dir(repo_root)
    config = directory / "config.yaml"
    if args.keys_action == "audit":
        roles = {a: k.proposed_role(a, ts.config.agent_usernames) for a in k.writers(repo_root)}
        findings = k.audit(repo_root, directory, roles, signing_mode=ts.config.signing_mode,
                           now=_dt.datetime.now(_dt.timezone.utc))
        if args.json:
            print(json.dumps([{"status": f.status, "text": f.text} for f in findings], indent=2))
        else:
            for f in findings:
                print(f"[{f.status}] {f.text}")
        failed = sum(f.status == "fail" for f in findings)
        print(f"{failed} check(s) failed", file=sys.stderr)
        return EXIT_USER_ERROR if failed else EXIT_SUCCESS
    if not config.is_file():
        print(f"error: htrac keys keeps the keys beside the host-protected config, and "
              f"{config} does not exist: run 'htrac setup' for the commands that make it",
              file=sys.stderr)
        return EXIT_USER_ERROR
    printing = bool(args.print)
    why = None
    if not printing and os.geteuid() != 0:
        printing, why = True, "not running as root"
    if not printing:
        problem = k.install_problem()
        if problem is not None:
            printing, why = True, f"refusing to run as root: {problem}"
    host = k.Host(directory, _dt.datetime.now(_dt.timezone.utc), as_root=True)
    agents = ts.config.agent_usernames
    after: list[str] = []

    if args.keys_action == "setup":
        accounts: dict[str, str] = {}
        for account in k.writers(repo_root):
            known = k.has_key(account)
            if known is False:
                print(f"skipped {account}: no key yet ({account} runs 'htrac keys init')")
                continue
            accounts[account] = k.proposed_role(account, agents)
        for account, role in sorted(accounts.items()):
            print(f"  {account}: can write the repository; certified as {role}:{account}")
        steps = k.plan_setup(host, accounts, config=config, mode=args.mode,
                             days=args.days, anchor=Path(args.anchor) if args.anchor else None)
        after = [
            f"Then, as the person: cp {directory / 'allowed_signers'} "
            f"{tracker_dir}/ and commit it (CI and other clones verify against it).",
            "Each person with a key runs 'htrac signing adopt' once, so the ops written "
            "before signing stay readable under enforce (ADR-0066 decision 9).",
            "The forge settings of ADR-0066 decision 7 (the anchors variable, a required "
            "check) are the owner's to make.",
        ]
    elif args.keys_action in ("certify", "renew"):
        role = args.role or k.proposed_role(args.account, agents)
        steps = k.plan_certify(host, args.account, role, args.days,
                               renew=args.keys_action == "renew")
    else:
        from hypergumbo_tracker.signing import build_gate, payload_digest

        gate = build_gate("enforce", ts.config.signing_accepted, ts._tracker_root)
        ops = k.ops_of(ts, args.account)
        kept = [(item, op) for item, op in ops
                if gate is not None and gate.trust is not None and gate.check(item, op) is None]
        steps = k.plan_revoke(host, args.account,
                              [payload_digest(item, op) for item, op in kept])
        print(f"{args.account} wrote {len(ops)} op(s); {len(kept)} verify now and fail "
              "once the key is revoked:")
        counts: dict[str, int] = {}
        for item, _ in kept:
            counts[item] = counts.get(item, 0) + 1
        for item, count in sorted(counts.items()):
            print(f"  {item}: {count} op(s)")
        if kept:
            after.append("To keep them, a person re-attests them: htrac signing adopt "
                         f"--digests {k.digests_file(host, args.account)}")
        after.append(f"Then, as the person: cp {directory / 'revoked.krl'} "
                     f"{directory / 'revoked.krl.sig'} {tracker_dir}/ and commit both.")

    if not steps:
        print("Nothing to change.")
        return EXIT_SUCCESS
    if printing:
        if why:
            print(f"({why}: printing the commands to review and run as root instead)",
                  file=sys.stderr)
        print(k.script(steps), end="")
    else:
        for n, step in enumerate(steps, 1):
            print(f"{n}. {step.says}")
        if not args.yes:
            try:
                answer = input(f"Make these {len(steps)} change(s)? [y/N] ")
            except EOFError:
                answer = ""
            if answer.strip().lower() not in ("y", "yes"):
                print("Nothing changed.")
                return EXIT_USER_ERROR
        k.run(steps)
        print(f"Done; {directory / k.LOG} has a line for each change.")
    for line in after:
        print(line)
    return EXIT_SUCCESS


def _cmd_verify(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'verify': check every op's signature, without a cache
    (ADR-0066 decision 5). Exit 0 only when every op verifies.

    The anchors are read where the config is read (``find_trust_root``). An
    op fails when it carries no signature of a scheme the config accepts and
    no manifest a person signed lists it (decision 9), or when its signature
    does not verify for the principal its ``by`` and ``actor`` name at its
    ``at``: the gate reads apply (``OpGate.check``), without its cache. The
    edit-mode log is local to a clone and not shared through git, so it is
    not checked here.
    """
    from hypergumbo_tracker.protected_config import ProtectedConfigError
    from hypergumbo_tracker.signing import (
        OpGate,
        TrustError,
        VerifiedCache,
        find_trust_root,
        load_manifests,
    )

    try:
        source = find_trust_root(ts._tracker_root / "tracker")
    except (TrustError, ProtectedConfigError) as e:
        print(f"error: {e}", file=sys.stderr)
        return EXIT_USER_ERROR
    if source is None:
        print(
            "error: no anchors to verify against: no allowed_signers where the "
            "config is read (run 'htrac keys setup' as root)",
            file=sys.stderr,
        )
        return EXIT_USER_ERROR
    manifested, manifest_problems = load_manifests(
        ts._tracker_root / "tracker", source.root,
    )
    gate = OpGate(
        "enforce", tuple(ts.config.signing_accepted), source.root, "",
        VerifiedCache(None), manifested, manifest_problems,
    )
    for problem in manifest_problems:
        print(f"warning: manifest not used: {problem}", file=sys.stderr)

    failures: list[dict[str, Any]] = []
    total = 0
    for t in Tier:
        store = ts._tier_stores[t]
        for path in store._list_item_files():
            item_id = store._id_from_filename(path)
            try:
                ops = _parse_ops_file(path)
            except CorruptFileError as e:
                failures.append({"item": item_id, "op": None, "reason": str(e)})
                continue
            for index, op in enumerate(ops):
                total += 1
                reason = gate.check(item_id, op)
                if reason is not None:
                    failures.append({
                        "item": item_id, "op": index, "type": op.get("op"),
                        "at": op.get("at"), "reason": reason,
                    })

    if args.json:
        print(json.dumps(
            {"anchors": source.where, "ops": total, "failed": failures,
             "manifested": len(manifested),
             "manifest_problems": list(manifest_problems)},
            indent=2, default=str,
        ))
    else:
        for f in failures:
            where = f"op {f['op']} ({f['type']}, {f['at']})" if f["op"] is not None else "file"
            print(f"{f['item']} {where}: {f['reason']}")
        print(
            f"{total} op(s) checked against the {source.where} anchors: "
            f"{len(failures)} failed"
        )
    return EXIT_SUCCESS if not failures else EXIT_USER_ERROR


def _cmd_validate(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'validate' subcommand."""
    from hypergumbo_tracker.validation import validate_all, validate_ops_file

    tracker_root = ts._tracker_root

    if args.files:
        from hypergumbo_tracker.validation import ValidationResult
        result = ValidationResult()
        for f in args.files:
            path = Path(f)
            if not path.exists():
                result.errors.append(f"{f}: file not found")
                continue
            result.merge(validate_ops_file(
                path, ts.config, check_locks=args.check_locks, gate=ts.canonical.gate,
            ))
    else:
        result = validate_all(
            tracker_root,
            config=ts.config,
            check_similar=args.similar,
            check_deep_similar=args.deep_similar,
            check_locks=args.check_locks,
            strict=args.strict,
        )

    if args.json:
        print(json.dumps({"errors": result.errors, "warnings": result.warnings}))
    else:
        for e in result.errors:
            print(f"ERROR: {e}")
        for w in result.warnings:
            print(f"WARNING: {w}")
        if result.ok:
            print("validation passed")

    return EXIT_SUCCESS if result.ok else EXIT_USER_ERROR


def _cmd_tags(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle the 'tags' subcommand and its sub-verbs.

    Dispatches to the read-only enumeration form (default), or to one of
    three editorial verbs: ``rename``, ``describe``, ``deprecate``. The
    enumeration form respects the parent parser's ``--json`` flag and the
    local ``--count`` flag; the editorial verbs touch the catalog file at
    ``<tracker_root>/tracker/tag_catalog.yaml`` and update
    ``last_modified`` on every affected entry.

    When the catalog file does not exist yet, the first run walks the op
    log to backfill ``created_on`` / ``last_used`` for every tag currently
    in use — see ``tag_catalog.ensure_catalog``. Later runs find the file
    and skip the walk, so the backfill cost is paid once.
    """
    from hypergumbo_tracker import tag_catalog

    tracker_root = ts._tracker_root
    action = getattr(args, "tags_action", None)
    if action == "rename":
        return _cmd_tags_rename(args, ts)
    if action == "describe":
        return _cmd_tags_describe(args, ts)
    if action == "deprecate":
        return _cmd_tags_deprecate(args, ts)

    # Default: enumerate. Backfill on first invocation.
    catalog = tag_catalog.ensure_catalog(tracker_root)

    # Build counts from the same tier set the design specifies (canonical
    # union workspace). Stealth is excluded from default enumeration.
    enum_tier_strs = tag_catalog.DEFAULT_ENUM_TIERS
    items = []
    for tier_str in enum_tier_strs:
        items.extend(ts.list_items(tier=Tier(tier_str)))
    counts = tag_catalog.count_tags(items)

    # Tags considered "in use" merge the count keyset with the catalog
    # keyset so that catalog-only tags (described but never affixed, or
    # deprecated after their last use) still surface in --json /
    # --count output. Plain ``tracker tags`` (no flags) lists only
    # currently-used tags.
    catalog_only = set(catalog.keys()) - set(counts.keys())

    if args.json:
        return _emit_tags_json(counts, catalog, catalog_only)

    if getattr(args, "count", False):
        return _emit_tags_count(counts, catalog)

    # Plain enumeration: only tags currently in use, alphabetical, one per
    # line. Catalog-only entries are intentionally hidden — they're
    # surfaced by --count and --json instead.
    for name in sorted(counts.keys()):
        print(name)
    return EXIT_SUCCESS


def _emit_tags_count(
    counts: dict[str, int],
    catalog: dict[str, Any],
) -> int:
    """Print the ``--count`` output: tag<TAB>count<TAB>status, one per line.

    Sorted by count desc then alpha. Catalog-only tags
    (count == 0) are included so deprecated-but-cleaned-up tags remain
    visible to the agent's existing-coverage check.
    """
    from hypergumbo_tracker import tag_catalog

    rows: list[tuple[str, int, str]] = []
    seen: set[str] = set()
    for name, count in counts.items():
        deprecated = bool(catalog.get(name) and catalog[name].deprecated)
        rows.append((name, count, tag_catalog.tag_status(count, deprecated)))
        seen.add(name)
    for name, entry in catalog.items():
        if name in seen:
            continue
        rows.append((name, 0, tag_catalog.tag_status(0, entry.deprecated)))
    rows.sort(key=lambda r: (-r[1], r[0]))
    for name, count, status in rows:
        print(f"{name}\t{count}\t{status}")
    return EXIT_SUCCESS


def _emit_tags_json(
    counts: dict[str, int],
    catalog: dict[str, Any],
    catalog_only: set[str],
) -> int:
    """Emit JSON: { "<tag>": { count, status, description, ... } }.

    Includes both currently-used tags (from counts) and catalog-only tags
    so deprecated-with-zero-uses entries are still visible to consumers
    that grep this output for ``deprecated`` status.
    """
    from hypergumbo_tracker import tag_catalog

    out: dict[str, dict[str, Any]] = {}
    for name in set(counts.keys()) | set(catalog.keys()):
        count = counts.get(name, 0)
        entry = catalog.get(name)
        deprecated = bool(entry and entry.deprecated)
        row: dict[str, Any] = {
            "count": count,
            "status": tag_catalog.tag_status(count, deprecated),
            "description": entry.description if entry else "",
            "created_on": entry.created_on if entry else None,
            "last_modified": entry.last_modified if entry else None,
            "last_used": entry.last_used if entry else None,
            "deprecated": deprecated,
            "in_favor_of": (
                entry.in_favor_of if (entry and entry.deprecated) else None
            ),
        }
        out[name] = row
    print(json.dumps(out, indent=2, sort_keys=True))
    _ = catalog_only  # currently merged via the union above; kept as
    # an explicit parameter to make the data-flow obvious to readers.
    return EXIT_SUCCESS


def _cmd_tags_rename(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Rewrite every item's tags list, replacing OLD with NEW.

    Idempotent (re-running after every item is migrated is a no-op) and
    de-duplicates when both names already coexist on the same item. The
    catalog normally gets a ``last_modified`` bump on both entries so
    the audit trail records both endpoints of the rename.

    Carve-out for legacy-format OLD endpoints (WI-hohov): when OLD
    violates ``_TAG_NAME_RE``, this is treated as a forward migration —
    no catalog entry is created under the regex-violating name, and any
    pre-existing legacy entry is dropped from the catalog. Without this,
    the catalog's save-time validator would reject the audit-trail bump
    and the rename verb would close the very migration path it exists
    to provide.
    """
    from hypergumbo_tracker import tag_catalog

    old, new = args.old, args.new
    if not tag_catalog._TAG_NAME_RE.match(new):
        print(
            f"error: --new tag {new!r} does not match "
            f"{tag_catalog._TAG_NAME_RE.pattern}",
            file=sys.stderr,
        )
        return EXIT_USER_ERROR
    if old == new:
        # Idempotent no-op rather than an error: the user-visible
        # postcondition (tags renamed) holds trivially.
        return EXIT_SUCCESS

    items_changed = 0
    for tier_str in tag_catalog.DEFAULT_ENUM_TIERS:
        tier = Tier(tier_str)
        for item in ts.list_items(tier=tier):
            if old not in item.tags:
                continue
            add_tags = [new] if new not in item.tags else []
            ts.update(
                item.id,
                add_fields={"tags": add_tags} if add_tags else None,
                remove_fields={"tags": [old]},
            )
            items_changed += 1

    # Catalog edit: bump last_modified on both endpoints. Normally we
    # record the old endpoint in the catalog (even if it wasn't
    # catalogued before) so the audit trail captures both halves of the
    # rename; without that, a rename of an uncatalogued tag would
    # silently leave the old name out of the post-rename catalog dump.
    #
    # Legacy-format old endpoints (WI-hohov) get a forward-migration
    # carve-out instead: the catalog's save-time validator rejects any
    # entry whose name violates ``_TAG_NAME_RE``, so if we tried to
    # retain the regex-violating old endpoint, the rename verb would
    # fail at save time — closing the very migration path it exists to
    # provide. For those, we drop any pre-existing catalog entry under
    # the old name and skip the audit-trail bump on the legacy half.
    # The audit trail loses one record on a name that can't legally
    # exist in the catalog anyway; the rename completes cleanly and
    # the catalog converges to a valid state.
    #
    # Don't carry description / deprecated forward by default — that's
    # the user's call via subsequent describe / deprecate verbs.
    catalog = tag_catalog.load_catalog(tag_catalog.catalog_path(ts._tracker_root))
    when = tag_catalog.now_utc()
    if tag_catalog._TAG_NAME_RE.match(old):
        old_entry = catalog.setdefault(
            old, tag_catalog.TagCatalogEntry(created_on=when),
        )
        old_entry.last_modified = when
        old_entry.last_used = when
    else:
        catalog.pop(old, None)
    new_entry = catalog.setdefault(
        new, tag_catalog.TagCatalogEntry(created_on=when),
    )
    new_entry.last_modified = when
    new_entry.last_used = when
    tag_catalog.save_catalog(
        tag_catalog.catalog_path(ts._tracker_root), catalog,
    )

    if args.json:
        print(json.dumps({"renamed": items_changed, "old": old, "new": new}))
    else:
        print(f"renamed {old} → {new} on {items_changed} item(s)")
    return EXIT_SUCCESS


def _cmd_tags_describe(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Set or read the description for a tag.

    With no TEXT, prints the current description (empty string if none).
    With TEXT, writes it and bumps ``last_modified``.
    """
    from hypergumbo_tracker import tag_catalog

    name = args.tag
    if not tag_catalog._TAG_NAME_RE.match(name):
        print(
            f"error: tag name {name!r} does not match "
            f"{tag_catalog._TAG_NAME_RE.pattern}",
            file=sys.stderr,
        )
        return EXIT_USER_ERROR

    catalog = tag_catalog.load_catalog(tag_catalog.catalog_path(ts._tracker_root))
    if args.text is None:
        entry = catalog.get(name)
        if entry is None:
            if args.json:
                print(json.dumps({"tag": name, "description": ""}))
            else:
                print("")
            return EXIT_SUCCESS
        if args.json:
            print(json.dumps({"tag": name, "description": entry.description}))
        else:
            print(entry.description)
        return EXIT_SUCCESS

    if "\n" in args.text:
        print(
            "error: description must be single-line",
            file=sys.stderr,
        )
        return EXIT_USER_ERROR

    when = tag_catalog.now_utc()
    entry = catalog.setdefault(
        name, tag_catalog.TagCatalogEntry(created_on=when),
    )
    entry.description = args.text
    entry.last_modified = when
    tag_catalog.save_catalog(
        tag_catalog.catalog_path(ts._tracker_root), catalog,
    )

    if args.json:
        print(json.dumps({"tag": name, "description": entry.description}))
    else:
        print(f"described {name}")
    return EXIT_SUCCESS


def _cmd_tags_deprecate(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Set the deprecated flag on a tag, optionally with a canonical replacement.

    Future ``tracker add --tag <deprecated>`` invocations emit a
    non-blocking warning that mentions the replacement (see
    ``_warn_deprecated_tags``). Existing usages are not auto-rewritten —
    cleanup is a separate ``tags rename`` operation on the human's
    schedule. This mirrors how ``DeprecationWarning`` behaves in Python:
    the deprecated thing keeps working while you migrate.
    """
    from hypergumbo_tracker import tag_catalog

    name = args.tag
    if not tag_catalog._TAG_NAME_RE.match(name):
        print(
            f"error: tag name {name!r} does not match "
            f"{tag_catalog._TAG_NAME_RE.pattern}",
            file=sys.stderr,
        )
        return EXIT_USER_ERROR
    in_favor_of = getattr(args, "in_favor_of", None)
    if in_favor_of and not tag_catalog._TAG_NAME_RE.match(in_favor_of):
        print(
            f"error: --in-favor-of {in_favor_of!r} does not match "
            f"{tag_catalog._TAG_NAME_RE.pattern}",
            file=sys.stderr,
        )
        return EXIT_USER_ERROR

    catalog = tag_catalog.load_catalog(tag_catalog.catalog_path(ts._tracker_root))
    when = tag_catalog.now_utc()
    entry = catalog.setdefault(
        name, tag_catalog.TagCatalogEntry(created_on=when),
    )
    entry.deprecated = True
    if in_favor_of is not None:
        entry.in_favor_of = in_favor_of
    entry.last_modified = when
    tag_catalog.save_catalog(
        tag_catalog.catalog_path(ts._tracker_root), catalog,
    )

    if args.json:
        print(json.dumps({"tag": name, "deprecated": True,
                          "in_favor_of": entry.in_favor_of}))
    else:
        suffix = (
            f" (in favor of {entry.in_favor_of})"
            if entry.in_favor_of else ""
        )
        print(f"deprecated {name}{suffix}")
    return EXIT_SUCCESS


def _warn_deprecated_tags(
    tracker_root: "Path",
    tags: list[str],
) -> None:
    """Emit one stderr warning per deprecated tag being applied.

    Called from ``_cmd_add`` and the ``--add-tag`` branch of
    ``_cmd_update`` before the underlying mutation runs. Warnings are
    non-blocking — the deprecation lifecycle is a *signal*, not a hard
    rejection, mirroring the ``deprecated_statuses`` precedent for kind
    statuses (see ``validation.py`` and the ``holding`` example in
    ``AGENTS.md``). A blocking gate would force migration churn at the
    moment a tag is deprecated, which is the wrong cost shape.
    """
    from hypergumbo_tracker import tag_catalog

    if not tags:
        return
    catalog = tag_catalog.load_catalog(tag_catalog.catalog_path(tracker_root))
    for t in tags:
        entry = catalog.get(t)
        if entry is None or not entry.deprecated:
            continue
        suffix = (
            f"; use {entry.in_favor_of} instead"
            if entry.in_favor_of else ""
        )
        print(
            f"warning: tag {t!r} is deprecated{suffix}",
            file=sys.stderr,
        )


def _cmd_count_todos(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'count-todos' subcommand."""
    from hypergumbo_tracker.stop_hook import count_todos

    try:
        count = count_todos(
            ts._tracker_root,
            hard=args.hard,
            soft=args.soft,
            config=ts.config,
        )
        if args.json:
            print(json.dumps({"count": count}))
        else:
            print(count)
        return EXIT_SUCCESS
    except Exception as e:
        print(f"error: count-todos failed: {e}", file=sys.stderr)
        return EXIT_USER_ERROR


def _cmd_hash_todos(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'hash-todos' subcommand."""
    from hypergumbo_tracker.stop_hook import hash_todos

    try:
        h = hash_todos(ts._tracker_root, config=ts.config)
        if args.json:
            print(json.dumps({"hash": h}))
        else:
            print(h)
        return EXIT_SUCCESS
    except Exception as e:
        print(f"error: hash-todos failed: {e}", file=sys.stderr)
        return EXIT_USER_ERROR


def _cmd_guidance(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'guidance' subcommand — generate stop hook guidance file."""
    from hypergumbo_tracker.stop_hook import generate_guidance

    guidance_dir = Path(args.guidance_dir) if args.guidance_dir else None

    try:
        path = generate_guidance(
            ts._tracker_root,
            guidance_dir=guidance_dir,
            config=ts.config,
        )
        if args.json:
            print(json.dumps({"path": path}))
        else:
            print(path)
        return EXIT_SUCCESS
    except Exception as e:
        print(f"error: guidance failed: {e}", file=sys.stderr)
        return EXIT_USER_ERROR


def _analysis_tiers(ts: TrackerSet) -> list[Tier]:
    """The tiers an analysis command reads: workspace scope sees only its own tiers."""
    if ts.config.scope == "workspace":
        return [Tier.WORKSPACE, Tier.STEALTH]
    return list(Tier)


def _cmd_clusters(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'clusters' subcommand — predicted clusters of the open items.

    TF-IDF cosine on masked item text, mutual top-k neighbours sharing at
    least `shared` neighbours (Jarvis-Patrick), ranked by mean pairwise cosine;
    the vectorizer is fitted on every non-deleted item so the IDF is stable
    while only the selected items are clustered. Rationale and the measurements
    behind the defaults: the module docstring of clusters.py.
    """
    fit_items: list[CompiledItem] = []
    for t in _analysis_tiers(ts):
        for item in ts._tier_stores[t]._compile_all():
            if item.status != "deleted":
                item.tier = t
                fit_items.append(item)
    if args.all:
        items = list(fit_items)
    elif args.status:
        wanted = {st for st in args.status.split(",") if st}
        items = [i for i in fit_items if i.status in wanted]
    else:
        resolved = set(ts.config.resolved_statuses)
        items = [i for i in fit_items if i.status not in resolved]
    clusters = compute_clusters(
        items, fit_items, id_pattern=id_pattern_for(ts.config), k=args.k, shared=args.shared,
    )
    clusters = [c for c in clusters if len(c.item_ids) >= args.min_size]
    if args.limit:
        clusters = clusters[: args.limit]
    by_id = {i.id: i for i in items}

    def members(cluster_ids: list[str]) -> list[CompiledItem]:
        return sorted((by_id[i] for i in cluster_ids), key=lambda i: (i.priority, i.id))

    if args.json:
        payload: dict[str, Any] = {
            "k": args.k, "shared": args.shared, "items": len(items), "fit_items": len(fit_items),
            "clusters": [
                {
                    "rank": rank, "size": len(c.item_ids),
                    "mean_similarity": round(c.mean_similarity, 4),
                    "members": [
                        {"id": m.id, "kind": m.kind, "status": m.status,
                         "priority": m.priority, "title": m.title}
                        for m in members(c.item_ids)
                    ],
                }
                for rank, c in enumerate(clusters, 1)
            ],
        }
        print(json.dumps(payload, indent=2))
        return EXIT_SUCCESS
    if not clusters:
        print(f"(no clusters)  {len(items)} item(s) considered; k={args.k}, shared={args.shared}")
        return EXIT_SUCCESS
    covered = sum(len(c.item_ids) for c in clusters)
    print(f"{len(clusters)} cluster(s) over {covered} of {len(items)} item(s)  "
          f"(k={args.k}, shared={args.shared}; fit on {len(fit_items)} items)")
    for rank, c in enumerate(clusters, 1):
        print(f"\n#{rank}  size {len(c.item_ids)}  mean similarity {c.mean_similarity:.2f}")
        for m in members(c.item_ids):
            print(f"    {m.id}  [{m.status}]  {m.title}")
    return EXIT_SUCCESS


def _cmd_priority_trend(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'priority-trend' — the open items' mean priority per day, as an SVG scatterplot.

    The history is replayed from each item's raw op log (see priority_trend.py).
    Text mode always writes the SVG (``--out``, default in the working
    directory); ``--json`` and ``--csv`` print the series instead and write the
    SVG only when ``--out`` is given. They are mutually exclusive.
    """
    if args.json and args.csv:
        print("error: --csv and --json are mutually exclusive", file=sys.stderr)
        return EXIT_USER_ERROR
    ops_by_item: dict[str, list[dict[str, Any]]] = {}
    for t in _analysis_tiers(ts):
        store = ts._tier_stores[t]
        for item_id, ops in store.item_ops():
            if store.gate is not None:
                ops, _ = store.gate.screen(item_id, ops)
            ops_by_item.setdefault(item_id, []).extend(ops)
    points = priority_trend(ops_by_item, ts.config.resolved_statuses, since=args.since, until=args.until)
    out = args.out if args.out is not None or args.json or args.csv else PRIORITY_TREND_DEFAULT_OUT
    if out is not None:
        Path(out).write_text(render_svg(points))
    if args.json:
        print(json.dumps({
            "resolved_statuses": list(ts.config.resolved_statuses),
            "svg": out,
            "points": [
                {"day": p.day.isoformat(), "open": p.open_count, "mean_priority": rounded_mean(p)}
                for p in points
            ],
        }, indent=2))
        return EXIT_SUCCESS
    if args.csv:
        print(render_csv(points), end="")
        return EXIT_SUCCESS
    if not points:
        print(f"wrote {out}: no days with history in this window")
        return EXIT_SUCCESS
    summary = f"wrote {out}: {len(points)} day(s), {points[0].day} to {points[-1].day}; "
    plotted = [p for p in points if p.mean_priority is not None]
    if not plotted:
        print(summary + "no open items on any day")
        return EXIT_SUCCESS
    a, b = plotted[0], plotted[-1]
    print(summary + f"mean priority of open items {a.mean_priority:.2f} ({a.open_count} open) on {a.day}"
          f" -> {b.mean_priority:.2f} ({b.open_count} open) on {b.day}")
    return EXIT_SUCCESS


def _iso_day(value: str) -> datetime.date:
    """argparse type for a ``YYYY-MM-DD`` day."""
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected YYYY-MM-DD, got {value!r}") from None


def _cmd_check_messages(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'check-messages' subcommand — show items with unread messages from a person."""
    tiers_to_check: list[Tier]
    if ts.config.scope == "workspace":
        tiers_to_check = [Tier.WORKSPACE, Tier.STEALTH]
    else:
        tiers_to_check = list(Tier)

    reader = _reader(ts)
    results: list[tuple[CompiledItem, list[DiscussionEntry], list[DiscussionEntry]]] = []
    for t in tiers_to_check:
        store = ts._tier_stores[t]
        for item in store._compile_all():
            msgs = reader.unread(item)
            if msgs:
                prior = _before_first_unread(item, msgs)
                if args.autolimit is not None and args.autolimit > 0:
                    msgs = msgs[-args.autolimit:]
                results.append((item, msgs, prior))

    # Sort by (priority, id)
    results.sort(key=lambda r: (r[0].priority, r[0].id))

    if args.json:
        out = []
        for item, msgs, prior in results:
            entry: dict[str, Any] = {
                "id": item.id,
                "title": item.title,
                "status": item.status,
                "priority": item.priority,
                "tier": item.tier.value if item.tier else None,
                "description": item.description or "",
                "pr_ref": item.pr_ref,
                "unread_messages": [
                    {"by": m.by, "actor": m.actor, "for": m.principal or None,
                     "at": m.at, "message": m.message, "is_summary": m.is_summary}
                    for m in msgs
                ],
            }
            # Include prior discussion (last 3 entries before unread)
            if prior:
                entry["prior_discussion"] = [
                    {"by": d.by, "actor": d.actor, "for": d.principal or None,
                     "at": d.at, "message": d.message}
                    for d in prior
                ]
            out.append(entry)
        print(json.dumps(out, indent=2))
    else:
        if not results:
            print("(no unread messages from a person)")
        else:
            for i, (item, msgs, prior) in enumerate(results):
                if i > 0:
                    print()
                tier_str = item.tier.value if item.tier else "unknown"
                print(f"{item.id}  P{item.priority}  {item.status}  "
                      f"[{tier_str}]  {item.title}")
                # Description (truncated to ~500 chars)
                if item.description:
                    desc = item.description[:500]
                    if len(item.description) > 500:
                        desc += "..."
                    print(f"  description: {desc}")
                if item.pr_ref:
                    print(f"  pr_ref: {item.pr_ref}")
                # Prior discussion (last 3 before unread)
                if prior:
                    print("  prior discussion:")
                    for d in prior:
                        msg_preview = d.message[:200]
                        if len(d.message) > 200:
                            msg_preview += "..."
                        print(f"    [{d.at}] {author_label(d.by, d.actor, d.principal)}: {msg_preview}")
                # Unread messages
                for m in msgs:
                    print(f"  [{m.at}] {author_label(m.by, m.actor, m.principal)}: {m.message}")

    return EXIT_SUCCESS


def _cmd_init(args: argparse.Namespace) -> int:
    """Handle 'init' subcommand — create tracker directory structure.

    HUMAN ONLY, as ADR-0013's command table designates (INV-mizid). The guard
    matters because this handler ends by calling ``config_lock`` on
    ``config.yaml`` whether or not the file already existed — so an agent
    running ``init`` against an established, human-owned config would hit the
    cross-user chmod path, whose fallback rewrites the file and hands ownership
    to the caller. The patterns come from ``agent_patterns_for``, the file
    ``load_config`` would read: on a protected host never the in-repo file,
    which the agent can write (WI-furub). When no config exists yet the
    built-in ``["*_agent"]`` applies, which is the case ``init`` runs in.
    """
    root = Path(args.tracker_root) if args.tracker_root else Path.cwd() / ".agent"

    by, username = resolve_actor(agent_patterns_for(root / "tracker"))
    if not is_person(by):
        print(
            f"error: init requires a person "
            f"(current user '{username}' is an agent)",
            file=sys.stderr,
        )
        return EXIT_USER_ERROR

    dirs = [
        root / "tracker" / ".ops",
        root / "tracker-workspace" / ".ops",
        root / "tracker-workspace" / "stealth",
    ]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)

    # Create .gitattributes for merge=union
    gitattributes = root / "tracker" / ".ops" / ".gitattributes"
    if not gitattributes.exists():
        gitattributes.write_text("*.ops merge=union\n")

    ws_gitattributes = root / "tracker-workspace" / ".ops" / ".gitattributes"
    if not ws_gitattributes.exists():
        ws_gitattributes.write_text("*.ops merge=union\n")

    # Create .gitignore for stealth tier
    stealth_gitignore = root / "tracker-workspace" / "stealth" / ".gitignore"
    if not stealth_gitignore.exists():
        stealth_gitignore.write_text("*.ops\n")

    # Create .gitignore for tracker dir (config.yaml is human-owned, gitignored)
    tracker_gitignore = root / "tracker" / ".gitignore"
    if not tracker_gitignore.exists():
        tracker_gitignore.write_text("config.yaml\n")

    # Copy config.yaml.template → config.yaml if template exists and config doesn't
    template_path = root / "tracker" / "config.yaml.template"
    config_path = root / "tracker" / "config.yaml"
    if template_path.exists() and not config_path.exists():
        import shutil
        shutil.copy2(template_path, config_path)

    # Enforce read-only on config.yaml (governance boundary)
    from hypergumbo_tracker.setup import config_lock
    config_lock(config_path)

    if args.json:
        print(json.dumps({"root": str(root)}))
    else:
        print(f"initialized tracker at {root}")
    return EXIT_SUCCESS


def _cmd_setup(args: argparse.Namespace) -> int:
    """Handle 'setup' subcommand — idempotent setup wizard."""
    from hypergumbo_tracker.setup import (
        format_results,
        generate_human_shim,
        results_to_json,
        run_setup,
    )

    # Dispatch to configure subcommand
    if getattr(args, "setup_action", None) == "configure":
        from hypergumbo_tracker.configure import run_configure

        if args.setup_root:
            root = Path(args.setup_root)
        else:
            root = _locate_tracker_root() or Path.cwd() / ".agent"

        return run_configure(root)

    # The existing .agent/ above cwd, or a new one in cwd. Setup is the
    # command that bootstraps a tracker, so a missing one is not an error: it
    # says what it creates once it is committed to creating it (after the
    # continue-as-agent question below; stderr under --json, which keeps
    # stdout one JSON document).
    creating = False
    if args.setup_root:
        root = Path(args.setup_root)
    else:
        located = _locate_tracker_root()
        creating = located is None
        root = located if located is not None else Path.cwd() / ".agent"

    # Warn if running as agent — config ownership and person-only fixes
    # work best when the human user runs setup.
    by, username = resolve_actor(agent_patterns_for(root / "tracker"))
    if not is_person(by) and sys.stdin.isatty() and not args.json:
        print(
            f"Warning: running as '{username}' (detected as agent).\n"
            "Setup works best when run from the person's account, because it can\n"
            "auto-fix config ownership and file permissions.\n"
        )
        try:
            answer = input("Continue as agent? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer not in ("y", "yes"):
            print(generate_human_shim(root))
            return EXIT_SUCCESS

    if creating:
        print(
            f"setup: no .agent/ directory here or above; creating the "
            f"tracker in {root}",
            file=sys.stderr if args.json else sys.stdout,
        )

    results = run_setup(
        root,
        with_policy_template=getattr(args, "with_policy_template", False),
    )

    if args.json:
        print(json.dumps(results_to_json(results), indent=2))
    else:
        text, _ = format_results(results)
        print(text)
        if is_person(by) and sys.stdin.isatty():
            _offer_default_root(root)

    # If there are errors, prompt before continuing (interactive only)
    errors = [r for r in results if r.status == "error"]
    if errors and sys.stdin.isatty() and not args.json:
        print(f"\n{len(errors)} error(s) found. These should be fixed before use.")
        try:
            answer = input("Continue anyway? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer not in ("y", "yes"):
            return EXIT_USER_ERROR

    has_errors = any(r.status == "error" for r in results)
    return EXIT_USER_ERROR if has_errors else EXIT_SUCCESS


def _cmd_cache_rebuild(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'cache-rebuild' subcommand."""
    if ts._caches is None:
        msg = "no cache directory available (not in a git repo?)"
        if args.json:
            print(json.dumps({"ok": False, "error": msg}))
        else:
            print(f"error: {msg}", file=sys.stderr)
        return EXIT_USER_ERROR

    for cache in ts._caches.values():
        cache.rebuild()

    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("cache rebuilt")
    return EXIT_SUCCESS


def _cmd_reconcile_reset(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'reconcile-reset' subcommand."""
    ts.reconcile_reset(args.item_id)
    if args.json:
        print(json.dumps({"ok": True}))
    else:
        print("reconciled")
    return EXIT_SUCCESS


def _cmd_fork_setup(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'fork-setup' subcommand — set scope to workspace."""
    by, _ = resolve_actor(ts.config.agent_usernames)
    if not is_person(by):
        print("error: fork-setup requires a person", file=sys.stderr)
        return EXIT_USER_ERROR

    # Write config.yaml with scope: workspace
    config_path = ts._tracker_root / "tracker" / "config.yaml"
    import yaml
    if config_path.exists():
        with open(config_path) as f:
            config_data = yaml.safe_load(f) or {}
    else:
        config_data = {}

    if "stop_hook" not in config_data:
        config_data["stop_hook"] = {}
    config_data["stop_hook"]["scope"] = "workspace"

    from hypergumbo_tracker.setup import config_lock, config_unlock
    config_unlock(config_path)
    with open(config_path, "w") as f:
        yaml.dump(config_data, f, default_flow_style=False)
    config_lock(config_path)

    if args.json:
        print(json.dumps({"ok": True, "scope": "workspace"}))
    else:
        print("scope set to 'workspace'")
    return EXIT_SUCCESS


def _cmd_sync(args: argparse.Namespace) -> int:
    """Handle 'sync' subcommand — push tracker changes via streamlined PR."""
    from hypergumbo_tracker.sync import (
        do_sync,
        preflight_check,
        prune_superseded_sync_branches,
    )

    repo_root = Path(
        subprocess.run(  # nosec B603, B607
            ["git", "rev-parse", "--show-toplevel"],  # noqa: S607
            cwd=args.tracker_root or None,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    )

    if getattr(args, "prune", False):
        # Deliberately BEFORE preflight: a superseded branch is by definition
        # one whose ops already reached the base, so there is usually nothing
        # local to sync when pruning is wanted. Gating this on changed_files
        # would make the command a no-op exactly when it is needed.
        pruned = prune_superseded_sync_branches(
            repo_root, base_branch=args.base_branch, dry_run=args.dry_run,
        )
        if not pruned:
            print("no superseded tracker-sync branches")
            return EXIT_SUCCESS
        verb = "would close" if args.dry_run else "closed"
        print(f"{verb} {len(pruned)} superseded tracker-sync branch(es):")
        for branch in pruned:
            print(f"  {branch}")
        return EXIT_SUCCESS

    pre = preflight_check(repo_root)
    if not pre.ok:
        print(f"error: {pre.error}", file=sys.stderr)
        return EXIT_USER_ERROR
    if not pre.changed_files:
        print("nothing to sync")
        return EXIT_SUCCESS
    if args.dry_run:
        print(f"would sync {len(pre.changed_files)} file(s):")
        for f in pre.changed_files:
            print(f"  {f}")
        return EXIT_SUCCESS
    result = do_sync(
        repo_root=repo_root,
        preflight=pre,
        base_branch=args.base_branch,
        ci_timeout=args.timeout,
    )
    if result.success:
        print(f"synced {result.files_synced} file(s) via {result.how()}")
    else:
        print(f"error: {result.error}", file=sys.stderr)
    return result.exit_code


def _cmd_migrate(args: argparse.Namespace) -> int:
    """Handle 'migrate' subcommand — convert markdown governance files to YAML ops."""
    from hypergumbo_tracker.migration import migrate

    tracker_root = Path(args.tracker_root) if args.tracker_root else Path.cwd() / ".agent"
    ledger_path = Path(args.ledger) if args.ledger else tracker_root / "invariant-ledger.md"
    if args.work_items:
        work_items_path = Path(args.work_items)
    else:
        config = _user_state_config(tracker_root, "migrate")
        if config is None:
            print(
                "migrate: pass --work-items: where work_items.md is by default "
                "depends on that config",
                file=sys.stderr,
            )
            return EXIT_USER_ERROR
        work_items_path = user_state.guidance_dir(
            config.state_dir, config.guidance_dir,
            user_state.clone_toplevel(tracker_root),
        ) / user_state.WORK_ITEMS_FILENAME

    result = migrate(
        ledger_path,
        work_items_path,
        tracker_root,
        dry_run=args.dry_run,
    )

    if args.json:
        print(json.dumps({
            "items_created": result.items_created,
            "items_skipped": result.items_skipped,
            "items_by_kind": result.items_by_kind,
            "errors": result.errors,
            "id_map": result.id_map,
            "dry_run": args.dry_run,
        }, indent=2))
    else:
        action = "would create" if args.dry_run else "created"
        print(f"{action} {result.items_created} items, skipped {result.items_skipped}")
        for kind, count in sorted(result.items_by_kind.items()):
            print(f"  {kind}: {count}")
        if result.errors:
            for err in result.errors:
                print(f"  ERROR: {err}", file=sys.stderr)

    return EXIT_SUCCESS if not result.errors else EXIT_USER_ERROR


def _detect_screen_altscreen_off() -> bool:
    """Return True if running inside GNU Screen with altscreen off.

    Detection strategy:
    1. Check STY env var — present only inside GNU Screen.
    2. Query Screen via ``screen -Q altscreen`` to check the setting.
    3. If the query fails (old Screen, no -Q support), assume altscreen is off
       because that is the GNU Screen default.
    """
    if not os.environ.get("STY"):
        return False
    try:
        result = subprocess.run(  # nosec B603, B607
            ["screen", "-Q", "altscreen"],  # noqa: S607
            capture_output=True, text=True, timeout=5,
        )
        # Output varies by version: "altscreen off", "off", etc.
        return "on" not in result.stdout.lower()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        # Can't query → assume off (the default)
        return True


_SCREEN_HINT = """\
Note: GNU Screen's 'altscreen' is off — TUI apps can't preserve your
scrollback. To fix permanently, add to ~/.screenrc:

    altscreen on

Then restart Screen (or run: screen -X altscreen on)."""


def _print_screen_warning() -> None:
    """Print the altscreen-off hint to stderr."""
    print(_SCREEN_HINT, file=sys.stderr)


def _tui_startup_summary(ts: TrackerSet) -> str:
    """Pre-load diagnostic: count ops files per tier and time the load.

    Returns a compact one-line summary like:
      "298 items (3 tiers, 12 compiled) in 0.43s"
    """
    # Count ops files per tier (cheap — directory listing only).
    file_counts: dict[str, int] = {}
    for t, store in ts._tier_stores.items():
        file_counts[t.value] = len(store._list_item_files())

    tier_str = ", ".join(
        f"{v} {k}" for k, v in file_counts.items() if v > 0
    )

    # Time the actual load.
    t0 = time.monotonic()
    items = ts.list_items()
    elapsed = time.monotonic() - t0

    return (
        f"{len(items)} items ({tier_str}) "
        f"loaded in {elapsed:.2f}s"
    )


def _cmd_tui(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'tui' subcommand — launch Textual TUI."""
    from hypergumbo_tracker.tui import TrackerApp
    from hypergumbo_tracker.sync import pending_sync_lines

    altscreen_off = _detect_screen_altscreen_off()
    if altscreen_off:
        _print_screen_warning()
        time.sleep(3)

    # Print startup diagnostics (visible during the pause before TUI).
    startup_msg = _tui_startup_summary(ts)
    sys.stderr.write(f"htrac: {startup_msg}\n")
    sys.stderr.flush()

    # Snapshot pending ops before TUI to detect mutations on exit.
    tracker_root = Path(args.tracker_root_resolved)
    try:
        repo_root = Path(
            subprocess.run(  # nosec B603, B607
                ["git", "rev-parse", "--show-toplevel"],  # noqa: S607
                capture_output=True, text=True, check=True,
            ).stdout.strip()
        )
        lines_before = pending_sync_lines(repo_root)
    except Exception:
        repo_root = None
        lines_before = 0

    app = TrackerApp(tracker_set=ts)
    app.run()

    # Reprint after TUI exits only when altscreen is off (TUI remnants
    # would still be visible and need the context line).
    if altscreen_off:
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
        _print_screen_warning()
        sys.stderr.write(f"htrac: {startup_msg}\n")
        sys.stderr.flush()

    # Auto-sync only if the TUI session actually wrote new ops.
    if repo_root is not None and not getattr(args, "no_auto_sync", False):
        lines_after = pending_sync_lines(repo_root)
        if lines_after > lines_before:
            _maybe_auto_sync(tracker_root)

    return EXIT_SUCCESS


#: The modules ``htrac serve`` needs that the base install does not bring: the
#: ``serve`` extra of ``pyproject.toml`` (a test keeps the two lists equal).
SERVE_DEPENDENCIES = ("starlette", "uvicorn", "watchfiles", "bcrypt", "webauthn")


def _require_serve_extra() -> None:
    """Exit 1 with the install command when a ``serve`` dependency is missing.

    Every module is looked up front (found, not imported), because ``serve``
    imports ``uvicorn`` and ``watchfiles`` only once the server starts: a
    missing one would otherwise surface as a traceback after "Starting htrac
    serve".
    """
    import importlib.util

    missing = [
        name for name in SERVE_DEPENDENCIES if importlib.util.find_spec(name) is None
    ]
    if missing:
        print(
            "error: htrac serve needs the web server dependencies, which are "
            f"not installed (missing: {', '.join(missing)}). Install them "
            "with: pip install 'hypergumbo-tracker[serve]'",
            file=sys.stderr,
        )
        raise SystemExit(EXIT_USER_ERROR)


def _cmd_serve(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'serve' subcommand — start/stop/status the web server."""
    _require_serve_extra()
    from hypergumbo_tracker.serve import (
        DEFAULT_PORT,
        default_pid_path,
        get_server_status,
        run_server,
        stop_server,
    )

    tracker_root = Path(args.tracker_root_resolved)
    pid_path = default_pid_path(tracker_root)

    if args.stop:
        if stop_server(pid_path):
            print("Server stopped.")
            return EXIT_SUCCESS
        print("No running server found.", file=sys.stderr)
        return EXIT_USER_ERROR

    if args.status:
        status = get_server_status(pid_path)
        if getattr(args, "json", False):
            import json
            print(json.dumps(status))
        elif status["running"]:
            print(f"Server running (PID {status['pid']})")
        elif "stale_pid" in status:
            print(f"Not running (stale PID file: {status['stale_pid']})")
        else:
            print("Not running.")
        return EXIT_SUCCESS

    port = args.port or DEFAULT_PORT
    print(f"Starting htrac serve on 127.0.0.1:{port}")
    run_server(port=port, pid_path=pid_path)
    return EXIT_SUCCESS


def _user_state_config(agent_dir: Path, command: str) -> TrackerConfig | None:
    """The config deciding where this user's files live, or None (said why).

    ``agent_dir`` is the ``.agent/`` directory. The commands that read those
    files without opening the tracker (``recover``, ``reconcile``, ``migrate``)
    load the config only for ``paths``; when it cannot be loaded they say so on
    stderr and decide for themselves.
    """
    import yaml

    from hypergumbo_tracker.protected_config import ProtectedConfigError

    try:
        return load_config(agent_dir / "tracker")
    except (
        ConfigValidationError, ProtectedConfigError, yaml.YAMLError, OSError,
        AttributeError, TypeError, ValueError,
    ) as exc:
        print(
            f"{command}: the tracker config could not be loaded ({exc})",
            file=sys.stderr,
        )
        return None


def _journal_roots(
    repo_root: Path, tracker_root: str | None, command: str
) -> list[Path]:
    """The journal roots ``recover`` and ``reconcile`` read for ``repo_root``.

    The ``HYPERGUMBO_TRACKER_JOURNAL_ROOT`` override, else the root for the
    config's ``paths.state_dir`` (the one the store mirrors every op to, since
    it writes only with that config loaded), then the original root
    (``~/hypergumbo_lab_notebook/tracker-ops-journal``) when that is another
    one: a repository with no config file runs on the built-in defaults, whose
    ``state_dir`` moved its journal on upgrade, and ops journalled before that
    are under the original root. A config that cannot be loaded now may have
    loaded then, so both built-in roots are read. Each root holds only this
    clone's ops, under its repo id. A ``state_dir`` naming a directory cannot
    be guessed when the config does not load.
    """
    from . import journal

    if os.environ.get(journal.JOURNAL_ROOT_ENV):
        return [journal.journal_root()]
    agent_dir = Path(tracker_root) if tracker_root else repo_root / ".agent"
    config = _user_state_config(agent_dir, command)
    if config is None:
        print(
            f"{command}: reading both default journal roots",
            file=sys.stderr,
        )
        return [
            journal.journal_root(None),
            journal.journal_root(user_state.STATE_DIR_XDG),
        ]
    active = journal.journal_root(config.state_dir)
    legacy = journal.journal_root(None)
    return [active] if active == legacy else [active, legacy]


def _cmd_recover(args: argparse.Namespace) -> int:
    """Handle 'recover' — restore pending ops from the out-of-repo journal.

    The journal (``journal.py``) is the durable write-ahead log that survives
    any working-tree-destroying git command (``reset --hard``, ``checkout``,
    ``clean``). ``recover`` union-restores its ops back into the worktree
    ``.ops`` files. Run it after such a command dropped pending ops; the
    recovery git hooks (``git-hook``, ``git_hooks.py``) run the same restore
    automatically. Idempotent
    and safe to run any time. Returns 0 (including a no-op), 1 if not in a git
    repository.
    """
    from . import journal
    from .store import _find_git_dir

    start = Path(args.tracker_root) if args.tracker_root else Path.cwd()
    git_dir = _find_git_dir(start.resolve())
    if git_dir is None:
        print(
            "recover: not inside a git repository — no journal to restore from.",
            file=sys.stderr,
        )
        return EXIT_USER_ERROR
    print(
        "recover: DEPRECATED — use `htrac reconcile`, which also flushes "
        "pending ops and fast-forwards. `recover` restores the journal and "
        "leaves the repo behind, which is how the other two steps get skipped.",
        file=sys.stderr,
    )
    for root in _journal_roots(git_dir.parent, args.tracker_root, "recover"):
        result = journal.recover(git_dir.parent, root)
        if result.restored:
            print(
                f"Recovered {len(result.restored)} ops file(s) from "
                f"{result.journal_dir}:",
                file=sys.stderr,
            )
            for rel in result.restored:
                print(f"  {rel}", file=sys.stderr)
        else:
            print(
                f"recover: nothing to restore (journal: {result.journal_dir})",
                file=sys.stderr,
            )
    return EXIT_SUCCESS


def _reconcile_fast_forward(repo_root: Path) -> tuple[bool, str]:
    """Fast-forward ``repo_root`` to its upstream; return (advanced, detail).

    Deliberately does NOT set the ``tracker-recover-disabled`` marker.
    ``do_sync`` sets it on purpose — without it a journalled-but-uncommitted op
    is restored as an untracked file mid-fetch and the reconciling fast-forward
    aborts on its own overwrite check. Here the opposite is wanted: the
    post-checkout and reference-transaction hooks should be LIVE, because
    restoring ops the pull disturbs is exactly their job.

    ``do_sync`` holds the marker for the WHOLE sync, not just around its fetch:
    it acquires it before its ``try`` and releases it in the matching
    ``finally``, so the span includes its CI poll. A legitimately held marker
    can therefore be old, which is why marker age is not a leak signal
    (WI-pohir).
    """
    from .sync import _git

    # sync._git is this package's single mockable VCS entry point; going
    # through it keeps the lint suppressions and the env handling in one place.
    proc = _git(repo_root, "pull", "--ff-only", check=False)
    return proc.returncode == 0, (proc.stderr or proc.stdout).strip()


def _cmd_reconcile(args: argparse.Namespace) -> int:
    """Handle 'reconcile' — flush pending ops, fast-forward, restore the journal.

    These are the three steps that a failed post-merge pull leaves an operator to
    run by hand, in order, each skipped when it is not needed. Every step reports
    what it did or why it did nothing: a silent step is indistinguishable from a
    step that was not needed, and that ambiguity is what sends the next reader
    back to doing it manually.

    Returns 0 on success (including a full no-op), 1 outside a repository or
    while the pull-request gate file .git/PR_PENDING exists, and ``do_sync``'s own exit code if the flush
    fails.
    """
    from . import journal
    from . import sync as _sync
    from .store import _find_git_dir

    start = Path(args.tracker_root) if args.tracker_root else Path.cwd()
    git_dir = _find_git_dir(start.resolve())
    if git_dir is None:
        print(
            "reconcile: not inside a git repository — nothing to reconcile.",
            file=sys.stderr,
        )
        return EXIT_USER_ERROR
    repo_root = git_dir.parent

    if (git_dir / "PR_PENDING").exists():
        print(
            f"reconcile: a pull request is in flight: {_sync.PR_GATE_DESCRIPTION} "
            "exists. Its writer may set the ops dirs aside and restore them "
            "around a rebase (auto-pr does), so syncing or fast-forwarding "
            "underneath it makes the two fight over the same files. Wait until "
            "the file is removed, then re-run.",
            file=sys.stderr,
        )
        return EXIT_USER_ERROR

    # 1. Flush pending ops upstream so the incoming commit no longer collides
    #    with them. do_sync takes no threshold argument — the line-count gate
    #    lives in its caller — so no synthetic mutation is needed to trip a
    #    counter, and the append-only log stays free of entries that mean
    #    nothing.
    pre = _sync.preflight_check(repo_root)
    if not pre.ok:
        print(f"reconcile: not flushing — {pre.error}", file=sys.stderr)
    elif not pre.changed_files:
        print("reconcile: nothing to flush", file=sys.stderr)
    elif args.dry_run:
        print(
            f"reconcile: would flush {len(pre.changed_files)} file(s)",
            file=sys.stderr,
        )
    else:
        result = _sync.do_sync(
            repo_root=repo_root,
            preflight=pre,
            base_branch=args.base_branch,
            ci_timeout=args.timeout,
        )
        if not result.success:
            # Stop here on purpose: advancing on top of ops that never reached
            # the remote is the collision this command exists to prevent.
            print(
                f"reconcile: flush failed, not fast-forwarding — {result.error}",
                file=sys.stderr,
            )
            return result.exit_code
        print(
            f"reconcile: flushed {result.files_synced} file(s) "
            f"via {result.how()}",
            file=sys.stderr,
        )

    # 2. Advance to the upstream now that the collision is gone.
    if args.dry_run:
        print("reconcile: would fast-forward to the upstream", file=sys.stderr)
    else:
        advanced, detail = _reconcile_fast_forward(repo_root)
        if advanced:
            print("reconcile: fast-forwarded to the upstream", file=sys.stderr)
        else:
            print(
                f"reconcile: fast-forward did not run:\n{detail}",
                file=sys.stderr,
            )

    # 3. Union-restore anything the journal holds that the worktree lacks.
    for root in _journal_roots(repo_root, args.tracker_root, "reconcile"):
        recovered = journal.recover(repo_root, root)
        if recovered.restored:
            print(
                f"reconcile: restored {len(recovered.restored)} ops file(s) "
                f"from {recovered.journal_dir}:",
                file=sys.stderr,
            )
            for rel in recovered.restored:
                print(f"  {rel}", file=sys.stderr)
        else:
            print(
                "reconcile: nothing to restore "
                f"(journal: {recovered.journal_dir})",
                file=sys.stderr,
        )
    return EXIT_SUCCESS


# ---------------------------------------------------------------------------
# Argparse setup
# ---------------------------------------------------------------------------


def _branch_argument(value: str) -> str:
    """argparse type for ``--base-branch``: a valid git branch name.

    The value becomes a git argument (``git fetch <remote> <branch>``), so it
    gets the config's ``sync.branch`` check (``models.ref_name_problem``).
    """
    problem = ref_name_problem(value, branch=True)
    if problem is not None:
        raise argparse.ArgumentTypeError(
            f"not a valid git branch name: {value!r} ({problem})"
        )
    return value


def _build_parser() -> argparse.ArgumentParser:
    """Build the full CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="hypergumbo-tracker",
        description="YAML-backed structured tracker for agent governance",
    )
    parser.add_argument(
        "--tracker-root", type=str, default=None,
        help="Path to .agent/ directory (default: the one here or above, else the one "
        "'htrac setup' saved for your account)",
    )
    parser.add_argument(
        "--json", action="store_true", default=False,
        help="Machine-readable JSON output",
    )
    parser.add_argument(
        "--no-auto-sync", dest="no_auto_sync", action="store_true",
        default=False,
        help="Disable auto-sync check after mutation commands",
    )

    sub = parser.add_subparsers(dest="command")

    # --- show ---
    p_show = sub.add_parser("show", help="Show detailed item info")
    p_show.add_argument("item_id", help="Item ID or prefix")
    # Undocumented from the front-page help on purpose (WI-zonur); surfaces only
    # in `show --help`. Default rendering suppresses tombstoned messages.
    p_show.add_argument(
        "--include-deleted", dest="include_deleted", action="store_true",
        help="Render tombstoned discussion messages with a [DELETED] marker",
    )
    p_show.add_argument(
        "--include-history", dest="include_history", action="store_true",
        help="Show prior text revisions for edited discussion messages",
    )

    # --- list ---
    p_list = sub.add_parser("list", help="List items with filters")
    p_list.add_argument("--status", action="append", help="Filter by status (repeatable)")
    p_list.add_argument(
        "--open", action="store_true", dest="open_filter",
        help="Show open items (todo_hard, todo_soft, violated, pending_validation, needs_human_review)",
    )
    p_list.add_argument("--kind", help="Filter by kind")
    p_list.add_argument("--tag", help="Filter by tag")
    p_list.add_argument("--tier", choices=["canonical", "workspace", "stealth"],
                        help="Filter by tier")
    p_list.add_argument("--limit", type=int, help="Max items to show")

    # --- ready ---
    p_ready = sub.add_parser("ready", help="Show actionable unblocked items")
    p_ready.add_argument("--limit", type=int, help="Max items to show")

    # --- log ---
    p_log = sub.add_parser("log", help="Show raw op log for an item")
    p_log.add_argument("item_id", help="Item ID or prefix")

    # --- add ---
    p_add = sub.add_parser("add", help="Add a new item")
    p_add.add_argument("--kind", required=True, help="Item kind")
    p_add.add_argument("--title", required=True, help="Item title")
    p_add.add_argument(
        "--status",
        help="Initial status (default: the config's default_status, else the "
        "first blocking status the kind allows)",
    )
    p_add.add_argument("--priority", type=int, help="Priority 0-4")
    p_add.add_argument("--parent", help="Parent item ID")
    p_add.add_argument("--tag", action="append", help="Tag (repeatable)")
    p_add.add_argument("--isbefore", action="append", help="Isbefore ID (repeatable)")
    p_add.add_argument("--description", help="Description text")
    p_add.add_argument(
        "--description-file", dest="description_file", metavar="FILE",
        help="Read description from a file (avoids shell quoting issues)",
    )
    p_add.add_argument(
        "--description-stdin", dest="description_stdin", action="store_true",
        help="Read description from stdin",
    )
    p_add.add_argument("--pr-ref", dest="pr_ref", help="PR reference")
    p_add.add_argument("--field", action="append", help="Field key=value (repeatable)")
    p_add.add_argument(
        "--force-field-key", action="store_true",
        help="Allow a custom --field key that differs from a DECLARED field "
             "only in spelling. Never allows a core attribute name.",
    )
    p_add.add_argument("--tier", choices=["canonical", "workspace", "stealth"],
                        default=None, help="Target tier (default: workspace)")

    # --- update ---
    p_update = sub.add_parser("update", help="Update an item")
    p_update.add_argument("item_id", help="Item ID or prefix")
    p_update.add_argument("--status", help="New status")
    p_update.add_argument("--priority", type=int, help="New priority 0-4")
    p_update.add_argument("--title", help="New title")
    p_update.add_argument("--parent", help="New parent")
    p_update.add_argument("--pr-ref", dest="pr_ref", help="New PR reference")
    p_update.add_argument("--description", help="New description")
    p_update.add_argument(
        "--description-file", dest="description_file", metavar="FILE",
        help="Read description from a file (avoids shell quoting issues)",
    )
    p_update.add_argument(
        "--description-stdin", dest="description_stdin", action="store_true",
        help="Read description from stdin",
    )
    p_update.add_argument("--add-tag", action="append", help="Add tag")
    p_update.add_argument("--remove-tag", action="append", help="Remove tag")
    p_update.add_argument("--add-isbefore", action="append", help="Add isbefore link")
    p_update.add_argument("--remove-isbefore", action="append", help="Remove isbefore link")
    p_update.add_argument("--add-duplicate-of", action="append",
                          help="Add duplicate-of link")
    p_update.add_argument("--remove-duplicate-of", action="append",
                          help="Remove duplicate-of link")
    p_update.add_argument("--add-not-duplicate-of", action="append",
                          help="Add not-duplicate-of link")
    p_update.add_argument("--remove-not-duplicate-of", action="append",
                          help="Remove not-duplicate-of link")
    p_update.add_argument("--add-blocked-by", action="append",
                          help="Inverse of --add-isbefore: sets isbefore link on the OTHER item "
                               "pointing to this item (repeatable)")
    p_update.add_argument("--remove-blocked-by", action="append",
                          help="Inverse of --remove-isbefore: removes isbefore link from the "
                               "OTHER item pointing to this item (repeatable)")
    p_update.add_argument("--field", action="append",
                           help="Field key=value (REPLACES entire fields dict — use --add-field for partial)")
    p_update.add_argument("--add-field", action="append", dest="add_field",
                           help="Add/update a single field key=value (repeatable, preserves other fields)")
    p_update.add_argument(
        "--force-field-key", action="store_true",
        help="Allow a custom --field key that differs from a DECLARED field "
             "only in spelling. Never allows a core attribute name.",
    )
    p_update.add_argument("--remove-field", action="append", dest="remove_field",
                           help="Remove a field by key (repeatable)")
    p_update.add_argument("--note", help="Add a discussion note (shorthand for discuss)")

    # --- discuss ---
    p_discuss = sub.add_parser("discuss", help="Add discussion to an item")
    p_discuss.add_argument("item_id", help="Item ID or prefix")
    p_discuss.add_argument("message", nargs="?", default="", help="Discussion message")
    p_discuss.add_argument("--clear", action="store_true", help="Clear discussion (person only)")
    p_discuss.add_argument("--summarize", type=str, default=None, metavar="TEXT",
                           help="Replace discussion with summary text")
    p_discuss.add_argument("--ack-thread", action="store_true",
                           help="Acknowledge unread messages from a person (required when replying to them)")

    # --- lock ---
    p_lock = sub.add_parser("lock", help="Lock fields on an item (person only)")
    p_lock.add_argument("item_id", help="Item ID or prefix")
    p_lock.add_argument("fields", nargs="+", help="Field names to lock")

    # --- unlock ---
    p_unlock = sub.add_parser("unlock", help="Unlock fields (person only)")
    p_unlock.add_argument("item_id", help="Item ID or prefix")
    p_unlock.add_argument("fields", nargs="+", help="Field names to unlock")

    # --- freeze ---
    p_freeze = sub.add_parser("freeze", help="Freeze an item (person only)")
    p_freeze.add_argument("item_id", help="Item ID or prefix")

    # --- unfreeze ---
    p_unfreeze = sub.add_parser("unfreeze", help="Unfreeze an item (person only)")
    p_unfreeze.add_argument("item_id", help="Item ID or prefix")

    # --- repair-drift ---
    p_repair_drift = sub.add_parser(
        "repair-drift", help="Repair drift: restore .ops from .frozen (person only)",
    )
    p_repair_drift.add_argument("item_id", help="Item ID or prefix")

    # --- promote ---
    p_promote = sub.add_parser("promote", help="Promote: workspace → canonical")
    p_promote.add_argument("item_id", help="Item ID or prefix")

    # --- demote ---
    p_demote = sub.add_parser("demote", help="Demote: canonical → workspace")
    p_demote.add_argument("item_id", help="Item ID or prefix")

    # --- stealth ---
    p_stealth = sub.add_parser("stealth", help="Stealth: workspace → stealth (person only)")
    p_stealth.add_argument("item_id", help="Item ID or prefix")

    # --- unstealth ---
    p_unstealth = sub.add_parser("unstealth", help="Unstealth: stealth → workspace (person only)")
    p_unstealth.add_argument("item_id", help="Item ID or prefix")

    # --- delete ---
    p_delete = sub.add_parser("delete", help="Delete an item (person only)")
    p_delete.add_argument("item_id", help="Item ID or prefix")

    # --- signing ---
    p_signing = sub.add_parser(
        "signing", help="Signed ops (ADR-0066): adopt (person only)",
    )
    signing_sub = p_signing.add_subparsers(dest="signing_action", required=True)
    p_adopt = signing_sub.add_parser(
        "adopt",
        help="Sign a manifest of the unsigned ops the repository holds now, so "
             "they stay readable under signing.mode enforce (person only)",
    )
    p_adopt.add_argument(
        "--digests", metavar="FILE",
        help="Sign only the ops this file lists (written by 'htrac keys revoke')",
    )

    # --- keys ---
    p_keys = sub.add_parser(
        "keys", help="Signing keys (ADR-0066 decision 11): init (each account), "
                     "setup | certify | renew | revoke (root)",
    )
    keys_sub = p_keys.add_subparsers(dest="keys_action", required=True)
    p_kinit = keys_sub.add_parser(
        "init", help="Make this account's signing key (or adopt one) and point "
                     "signing.key at the certificate root will issue",
    )
    p_kinit.add_argument("--key", help="Adopt this private key instead of making one")
    p_kinit.add_argument("--rotate", action="store_true",
                         help="Move the existing key aside and make a new one")
    root_parent = argparse.ArgumentParser(add_help=False)
    root_parent.add_argument("--print", action="store_true",
                             help="Print the commands as a script instead of running them")
    root_parent.add_argument("--yes", action="store_true", help="Do not ask before changing")
    root_parent.add_argument("--days", type=int, default=365,
                             help="How long a certificate is valid (default 365)")
    p_ksetup = keys_sub.add_parser(
        "setup", parents=[root_parent],
        help="Root: the anchor, a certificate for each account that can write the "
             "repository, and signing.mode",
    )
    p_ksetup.add_argument("--mode", choices=["warn", "enforce"], default="warn",
                          help="signing.mode to set (default warn)")
    p_ksetup.add_argument("--anchor", help="Take this anchor key instead of making one")
    for name, text in (
        ("certify", "Root: certify an account's key as it is now (new, rotated, or a new account)"),
        ("renew", "Root: reissue an account's certificate for the key already certified"),
    ):
        p = keys_sub.add_parser(name, parents=[root_parent], help=text)
        p.add_argument("account")
        p.add_argument("--role", choices=["person", "agent"],
                       help="The role (default: the one the config proposes)")
    p_krevoke = keys_sub.add_parser(
        "revoke", parents=[root_parent],
        help="Root: revoke an account's key; its ops fail unless a person re-attests them",
    )
    p_krevoke.add_argument("account")
    keys_sub.add_parser(
        "audit",
        help="Check what signed ops rest on, a line each; exit 1 on a failure "
             "(root sees everything; another account, what it can read)",
    )

    # --- verify ---
    sub.add_parser(
        "verify",
        help="Check every op's signature against the anchors (ADR-0066); "
             "exit 1 on any failure",
    )

    # --- validate ---
    p_validate = sub.add_parser("validate", help="Validate tracker data")
    p_validate.add_argument("files", nargs="*", help="Specific files to validate")
    p_validate.add_argument("--similar", action="store_true",
                            help="Check SimHash near-duplicates")
    p_validate.add_argument("--deep-similar", action="store_true",
                            dest="deep_similar",
                            help="Check embedding-based near-duplicates (requires dedup extras)")
    p_validate.add_argument("--strict", action="store_true",
                            help="Treat warnings as errors")
    p_validate.add_argument("--check-locks", action="store_true",
                            help="Check for lock violations")

    # --- count-todos ---
    p_count = sub.add_parser("count-todos", help="Count blocking items")
    p_count.add_argument("--hard", action="store_true", help="Hard-blocking only")
    p_count.add_argument("--soft", action="store_true", help="Soft-blocking only")

    # --- hash-todos ---
    sub.add_parser("hash-todos", help="SHA256 fingerprint of blocking items")

    # --- guidance ---
    p_guidance = sub.add_parser("guidance", help="Generate stop hook guidance file")
    p_guidance.add_argument("--guidance-dir", dest="guidance_dir",
                            help="Directory for guidance output (default: the config's "
                                 "guidance directory, see paths.state_dir)")

    # --- check-messages ---
    p_checkmsg = sub.add_parser("check-messages",
                                help="Show items with unread discussion messages from a person")
    p_checkmsg.add_argument("--autolimit", type=int, default=None,
                            help="Limit to last N unread messages per item")

    # --- clusters ---
    p_clusters = sub.add_parser("clusters",
                                help="Predicted clusters of open items (TF-IDF cosine kNN, Jarvis-Patrick)")
    p_clusters.add_argument("--k", type=int, default=DEFAULT_K,
                            help=f"neighbours per item (default {DEFAULT_K})")
    p_clusters.add_argument("--shared", type=int, default=DEFAULT_SHARED,
                            help=f"shared neighbours required for an edge (default {DEFAULT_SHARED})")
    p_clusters.add_argument("--status", default=None,
                            help="comma-separated statuses to cluster (default: every non-resolved status)")
    p_clusters.add_argument("--all", action="store_true", default=False,
                            help="cluster every non-deleted item, resolved ones included")
    p_clusters.add_argument("--min-size", dest="min_size", type=int, default=2,
                            help="drop clusters smaller than this (default 2)")
    p_clusters.add_argument("--limit", type=int, default=None, help="show only the top N clusters")

    p_trend = sub.add_parser(
        "priority-trend",
        help="SVG scatterplot of the open items' mean priority, one point per day",
    )
    p_trend.add_argument("--out", default=None,
                         help=f"SVG path (default {PRIORITY_TREND_DEFAULT_OUT}; with --json or --csv, none unless given)")
    p_trend.add_argument("--csv", action="store_true", default=False,
                         help="print the series as CSV (day,open,mean_priority) instead of the summary")
    p_trend.add_argument("--since", type=_iso_day, default=None, help="first day, YYYY-MM-DD (UTC)")
    p_trend.add_argument("--until", type=_iso_day, default=None, help="last day, YYYY-MM-DD (UTC)")

    # --- init ---
    sub.add_parser("init", help="Initialize tracker directory structure")
    sub.add_parser(
        "recover",
        help="DEPRECATED (use `reconcile`): restore pending ops from the "
        "out-of-repo journal only, leaving the repo behind the upstream",
    )
    p_git_hook = sub.add_parser(
        "git-hook",
        help="What the reference-transaction and post-checkout git hooks run: "
        "restore pending ops the git command dropped. Silent; always exits 0",
    )
    p_git_hook.add_argument(
        "hook_name", metavar="HOOK",
        help="reference-transaction or post-checkout (anything else does nothing)",
    )
    p_git_hook.add_argument(
        "hook_args", metavar="ARG", nargs=argparse.REMAINDER,
        help="the arguments git passed the hook",
    )
    p_reconcile = sub.add_parser(
        "reconcile",
        help="Flush pending ops, fast-forward, and restore the journal — the "
        "three steps a failed post-merge pull leaves behind",
    )
    p_reconcile.add_argument(
        "--base-branch", dest="base_branch", default=None,
        type=_branch_argument,
        help="Target branch for the flush (default: the config's sync.branch)",
    )
    p_reconcile.add_argument(
        "--timeout", type=int, default=300,
        help="CI timeout in seconds for the flush (default: 300)",
    )
    p_reconcile.add_argument(
        "--dry-run", dest="dry_run", action="store_true",
        help="Report what each step would do without doing any of it",
    )

    # --- setup ---
    p_setup = sub.add_parser("setup", help="Idempotent setup wizard (diagnose + fix)")
    p_setup.add_argument("setup_action", nargs="?", default=None,
                         choices=["configure"],
                         help="'configure' for interactive config editor")
    p_setup.add_argument("--root", dest="setup_root",
                         help="Path to .agent/ directory (default: auto-detect or cwd/.agent)")
    p_setup.add_argument("--with-policy-template", action="store_true",
                         dest="with_policy_template",
                         help="Scaffold a project-owned tracker status policy section in AGENTS.md")

    # --- cache-rebuild ---
    sub.add_parser("cache-rebuild", help="Rebuild SQLite read cache")

    # --- textconv (git diff driver; see ADR-0013 §"Local diff declutter") ---
    p_textconv = sub.add_parser(
        "textconv",
        help="Emit compiled state for a .ops file (git textconv diff driver)",
    )
    p_textconv.add_argument("file", help="Path to .ops file")

    # --- reconcile-reset ---
    p_recon = sub.add_parser("reconcile-reset",
                             help="Reset cross-tier conflict (person only)")
    p_recon.add_argument("item_id", help="Item ID")

    # --- fork-setup ---
    sub.add_parser("fork-setup", help="Set scope to workspace (person only)")

    # --- migrate ---
    p_migrate = sub.add_parser("migrate", help="Migrate markdown governance files to YAML ops")
    p_migrate.add_argument("--ledger", help="Path to invariant-ledger.md (default: .agent/)")
    p_migrate.add_argument("--work-items", dest="work_items",
                           help="Path to work_items.md (default: work_items.md in the "
                                "config's guidance directory)")
    p_migrate.add_argument("--dry-run", dest="dry_run", action="store_true",
                           help="Report what would be done without writing files")

    # --- sync ---
    p_sync = sub.add_parser(
        "sync", help="Push tracker changes via streamlined PR workflow"
    )
    p_sync.add_argument(
        "--base-branch", dest="base_branch", default=None,
        type=_branch_argument,
        help="Target branch (default: the config's sync.branch)",
    )
    p_sync.add_argument(
        "--timeout", type=int, default=300,
        help="CI timeout in seconds (default: 300)",
    )
    p_sync.add_argument(
        "--dry-run", dest="dry_run", action="store_true",
        help="Show what would be synced without pushing",
    )
    p_sync.add_argument(
        "--prune", action="store_true",
        help=(
            "Close superseded tracker-sync PRs instead of syncing. A branch is "
            "superseded only when merging it into the base produces the base's "
            "own tree, i.e. it carries nothing the base lacks. Combine with "
            "--dry-run to report without closing."
        ),
    )

    # --- tui ---
    sub.add_parser("tui", help="Launch interactive TUI (requires textual)")

    # --- serve ---
    p_serve = sub.add_parser(
        "serve",
        help="Start web server for remote access (requires starlette, uvicorn)",
    )
    p_serve.add_argument(
        "--stop", action="store_true",
        help="Stop a running serve process",
    )
    p_serve.add_argument(
        "--status", action="store_true",
        help="Show status of running serve process",
    )
    p_serve.add_argument(
        "--port", type=int, default=None,
        help="Port to bind (default: 7380)",
    )

    # --- deps ---
    p_deps = sub.add_parser("deps", help="Show dependency graph for an item")
    p_deps.add_argument("item_id", help="Item ID or prefix")

    # --- tags ---
    # Tag catalog enumeration + lifecycle verbs (rename/describe/deprecate).
    # Why nested subparsers: the read-only forms (`tags`, `tags --count`,
    # `tags --json`) and the editorial verbs (`tags rename OLD NEW`, etc.)
    # share a tag namespace but have different argument shapes; nested
    # subparsers let argparse validate each shape without conditional
    # parsing in the handler.
    p_tags = sub.add_parser(
        "tags", help="Enumerate / rename / describe / deprecate tags",
    )
    p_tags.add_argument(
        "--count", action="store_true",
        help="Show tag counts and statuses (sorted by count desc then alpha)",
    )
    tags_sub = p_tags.add_subparsers(dest="tags_action")
    p_tags_rename = tags_sub.add_parser(
        "rename", help="Rewrite every item's tags list, replacing OLD with NEW",
    )
    p_tags_rename.add_argument("old", help="Existing tag name")
    p_tags_rename.add_argument("new", help="Replacement tag name")
    p_tags_describe = tags_sub.add_parser(
        "describe", help="Set or read the description for a tag",
    )
    p_tags_describe.add_argument("tag", help="Tag name")
    p_tags_describe.add_argument(
        "text", nargs="?", default=None,
        help="Description text; omit to print the current description",
    )
    p_tags_deprecate = tags_sub.add_parser(
        "deprecate",
        help="Mark a tag deprecated; optionally point to a canonical replacement",
    )
    p_tags_deprecate.add_argument("tag", help="Tag name to deprecate")
    p_tags_deprecate.add_argument(
        "--in-favor-of", dest="in_favor_of", default=None,
        help="Canonical replacement tag (mentioned in deprecation warnings)",
    )

    # --- batch ---
    p_batch = sub.add_parser(
        "batch",
        help="Run multiple operations from a .htrac file with deferred auto-sync",
    )
    p_batch.add_argument(
        "file", help="Path to .htrac batch file, or '-' for stdin",
    )

    # --- edit-mode (WI-zonur) ---
    p_em = sub.add_parser(
        "edit-mode",
        help="Open/close/inspect the per-message edit-mode window (human only "
             "for on/off; status is informational)",
    )
    em_sub = p_em.add_subparsers(dest="edit_mode_action", required=True)
    p_em_on = em_sub.add_parser(
        "on",
        help="Open an edit-mode window authorizing delete-msg/undelete-msg/"
             "edit-msg-text ops",
    )
    p_em_on.add_argument(
        "--ttl", default=None,
        help="Window TTL: '30m' (default), '1h', '600s', or raw seconds. "
             "Max 60 min.",
    )
    p_em_on.add_argument(
        "--cap-max", dest="cap_max", type=int, default=500,
        help="Max delete-msg+edit-msg-text ops per window (default 500)",
    )
    em_sub.add_parser("off", help="Close any open edit-mode window early")
    em_sub.add_parser("status", help="Show current edit-mode state")

    # --- delete-msg (WI-zonur) ---
    p_dm = sub.add_parser(
        "delete-msg",
        help="Tombstone a single discussion message by its nonce "
             "(requires open edit-mode window)",
    )
    p_dm.add_argument("item_id", help="Item ID or prefix")
    p_dm.add_argument(
        "target_nonce", help="4-char hex nonce of the message to tombstone",
    )
    p_dm.add_argument(
        "--reason", required=True,
        help="Required free-text reason (<=100 chars)",
    )

    # --- undelete-msg (WI-zonur) ---
    p_um = sub.add_parser(
        "undelete-msg",
        help="Restore a tombstoned discussion message "
             "(requires open edit-mode window)",
    )
    p_um.add_argument("item_id", help="Item ID or prefix")
    p_um.add_argument(
        "target_nonce", help="4-char hex nonce of the message to restore",
    )
    p_um.add_argument(
        "--reason", required=True,
        help="Required free-text reason (<=100 chars)",
    )

    # --- edit-msg-text (WI-zonur) ---
    p_em2 = sub.add_parser(
        "edit-msg-text",
        help="Replace the text of a discussion message "
             "(requires open edit-mode window)",
    )
    p_em2.add_argument("item_id", help="Item ID or prefix")
    p_em2.add_argument(
        "target_nonce", help="4-char hex nonce of the message to edit",
    )
    p_em2.add_argument(
        "--new-text", dest="new_text", required=True,
        help="Replacement message text",
    )
    p_em2.add_argument(
        "--reason", required=True,
        help="Required free-text reason (<=100 chars)",
    )

    return parser


# ---------------------------------------------------------------------------
# Batch command
# ---------------------------------------------------------------------------


# Commands allowed inside a batch file. Read-only commands (show, list, etc.)
# are excluded since they don't produce mutations.
_BATCH_ALLOWED_COMMANDS: frozenset[str] = frozenset({
    "add", "update", "discuss", "lock", "unlock",
    "promote", "demote",
})


def _parse_batch_line(line: str) -> list[str] | None:
    """Parse one line from a .htrac batch file into argv tokens.

    Returns None for comments and blank lines. Uses shlex to handle
    quoted arguments (e.g., discuss WI-test "Fixed in PR #100").
    """
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    import shlex

    return shlex.split(stripped)


def _cmd_batch(args: argparse.Namespace, ts: TrackerSet) -> int:
    """Handle 'batch' subcommand.

    Reads a .htrac file (or stdin) with one tracker command per line.
    Executes each command sequentially. Auto-sync is NOT triggered between
    operations — the caller (main()) fires it once after batch completes.

    Each operation is individually atomic: if op #3 fails, ops #1 and #2
    still stand. This is NOT transactional — there is no rollback.
    """
    # Read batch input
    if args.file == "-":
        lines = sys.stdin.readlines()
    else:
        batch_path = Path(args.file)
        if not batch_path.exists():
            print(f"error: batch file not found: {args.file}", file=sys.stderr)
            return EXIT_USER_ERROR
        lines = batch_path.read_text().splitlines(keepends=True)

    # Parse into operations
    operations: list[tuple[int, list[str]]] = []
    for line_num, line in enumerate(lines, 1):
        tokens = _parse_batch_line(line)
        if tokens is not None:
            operations.append((line_num, tokens))

    if not operations:
        if args.json:
            print(json.dumps({"ok": True, "results": []}))
        else:
            print("batch: 0 operations (nothing to do)")
        return EXIT_SUCCESS

    # Build a sub-parser for dispatching individual operations
    # We reuse the existing parser's subcommand set
    sub_parser = _build_parser()

    results: list[dict[str, Any]] = []
    succeeded = 0
    failed = 0

    for line_num, tokens in operations:
        cmd_name = tokens[0] if tokens else "?"
        if cmd_name not in _BATCH_ALLOWED_COMMANDS:
            msg = f"line {line_num}: '{cmd_name}' not allowed in batch"
            print(f"  FAIL {msg}", file=sys.stderr)
            results.append({
                "line": line_num, "command": cmd_name,
                "ok": False, "error": msg,
            })
            failed += 1
            continue

        # Parse the tokens using the full CLI parser, injecting global flags
        full_argv = [
            "--tracker-root", str(args.tracker_root_resolved),
            "--no-auto-sync",
        ]
        if args.json:
            full_argv.append("--json")
        full_argv.extend(tokens)

        try:
            sub_args = sub_parser.parse_args(full_argv)
        except SystemExit:
            msg = f"line {line_num}: invalid arguments for '{cmd_name}'"
            print(f"  FAIL {msg}", file=sys.stderr)
            results.append({
                "line": line_num, "command": cmd_name,
                "ok": False, "error": msg,
            })
            failed += 1
            continue

        # Dispatch — map command to handler
        handler_map: dict[str, Any] = {
            "add": _cmd_add,
            "update": _cmd_update,
            "discuss": _cmd_discuss,
            "lock": _cmd_lock,
            "unlock": _cmd_unlock,
            "promote": _cmd_promote,
            "demote": _cmd_demote,
        }
        handler = handler_map.get(sub_args.command)
        if handler is None:  # pragma: no cover
            msg = f"line {line_num}: no handler for '{cmd_name}'"
            results.append({
                "line": line_num, "command": cmd_name,
                "ok": False, "error": msg,
            })
            failed += 1
            continue

        # Capture stdout for JSON mode (each sub-command prints its own output)
        import io

        old_stdout = sys.stdout
        buf = io.StringIO()
        if args.json:
            sys.stdout = buf

        try:
            exit_code = handler(sub_args, ts)
            if exit_code == EXIT_SUCCESS:
                succeeded += 1
                result_entry: dict[str, Any] = {
                    "line": line_num, "command": cmd_name, "ok": True,
                }
                if args.json:
                    sub_out = buf.getvalue().strip()
                    if sub_out:
                        try:
                            result_entry["output"] = json.loads(sub_out)
                        except json.JSONDecodeError:  # pragma: no cover
                            result_entry["output"] = sub_out
                results.append(result_entry)
            else:
                failed += 1
                results.append({
                    "line": line_num, "command": cmd_name,
                    "ok": False, "error": f"exit code {exit_code}",
                })
        except (
            ItemNotFoundError, AmbiguousPrefixError,
            PersonAuthorityError, LockedFieldError, FrozenItemError,
        ) as e:
            failed += 1
            msg = f"line {line_num}: {e}"
            print(f"  FAIL {msg}", file=sys.stderr)
            results.append({
                "line": line_num, "command": cmd_name,
                "ok": False, "error": str(e),
            })
        except Exception as e:  # pragma: no cover — catch-all for unexpected errors
            failed += 1
            msg = f"line {line_num}: {e}"
            print(f"  FAIL {msg}", file=sys.stderr)
            results.append({
                "line": line_num, "command": cmd_name,
                "ok": False, "error": str(e),
            })
        finally:
            sys.stdout = old_stdout

    total = succeeded + failed
    if args.json:
        print(json.dumps({
            "ok": failed == 0,
            "total": total,
            "succeeded": succeeded,
            "failed": failed,
            "results": results,
        }))
    else:
        status = "ok" if failed == 0 else "FAIL"
        print(f"batch: {succeeded}/{total} succeeded ({status})")
        if failed > 0:
            for r in results:
                if not r["ok"]:
                    print(
                        f"  line {r['line']}: {r['command']} — {r.get('error', '?')}",
                        file=sys.stderr,
                    )

    return EXIT_SUCCESS if failed == 0 else EXIT_USER_ERROR


# ---------------------------------------------------------------------------
# Auto-sync
# ---------------------------------------------------------------------------


_SYNC_COOLDOWN_SECONDS = 1800  # 30 minutes between retry attempts
_SYNC_MAX_CONSECUTIVE_FAILURES = 3  # disable autonomous mode after this many
_SYNC_PR_WAIT_TIMEOUT = 900  # 15 min max wait for in-flight PR
_SYNC_PR_WAIT_INTERVAL = 10  # seconds between PR_PENDING checks


def _escalate_disable_autonomous(repo_root: Path, fail_count: int) -> None:
    """Disable autonomous mode after too many consecutive sync failures.

    Writes ``OFF`` to ``AUTONOMOUS_MODE.txt`` and prints a prominent
    warning.  This prevents runaway PR creation when the sync mechanism
    is persistently broken.
    """
    mode_file = repo_root / "AUTONOMOUS_MODE.txt"
    try:
        current = mode_file.read_text().strip() if mode_file.exists() else "OFF"
    except OSError:  # pragma: no cover
        current = "UNKNOWN"
    if current == "OFF":
        return
    try:
        mode_file.write_text("OFF\n")
    except OSError:  # pragma: no cover
        print(
            "auto-sync: CRITICAL: could not write AUTONOMOUS_MODE.txt",
            file=sys.stderr,
        )
        return
    print(
        f"auto-sync: ESCALATION — {fail_count} consecutive sync failures. "
        f"Autonomous mode disabled (was {current}).",
        file=sys.stderr,
    )


def _maybe_auto_sync(tracker_root: Path) -> None:
    """Check if pending tracker ops exceed the threshold and trigger sync.

    Reads the threshold from ``TRACKER_AUTO_SYNC_THRESHOLD`` env var
    (default: ``AUTO_SYNC_DEFAULT_THRESHOLD``, 80; 0 = disabled).  Runs ``preflight_check()`` and
    ``do_sync()`` if the threshold is exceeded.  All output goes to stderr
    to preserve ``--json`` stdout.  Exceptions are caught and logged — this
    function never raises.  In a repository without the sync remote (the
    config's ``sync.remote``) it does nothing.

    PR Wait Gate
    ~~~~~~~~~~~~
    Before syncing, checks for ``.git/PR_PENDING``, the pull-request gate file
    (hypergumbo's ``auto-pr`` creates it while polling CI; any tool may).  If present, waits up to 15 minutes for the
    in-flight PR to finish.  This prevents sync from advancing ``dev``
    while a feature PR is mid-CI-poll, which would cause the feature PR to
    fail with a 405 "head behind base branch" on merge.

    Circuit Breaker
    ~~~~~~~~~~~~~~~
    When sync fails, a marker file (``.git/TRACKER_SYNC_FAILED``) is
    written with the failure count and timestamp (``count:timestamp``).
    Subsequent calls skip sync for 30 minutes to prevent runaway PR
    creation.  After ``_SYNC_MAX_CONSECUTIVE_FAILURES`` consecutive
    failures, autonomous mode is disabled by writing ``OFF`` to
    ``AUTONOMOUS_MODE.txt``.  On success, the marker is removed.
    """
    from hypergumbo_tracker.sync import (
        AUTO_SYNC_DEFAULT_THRESHOLD,
        PR_GATE_DESCRIPTION,
        do_sync,
        pending_sync_lines,
        preflight_check,
        prune_superseded_sync_branches,
        remote_configured,
        sync_target,
    )

    try:
        threshold_str = os.environ.get(
            "TRACKER_AUTO_SYNC_THRESHOLD",
            str(AUTO_SYNC_DEFAULT_THRESHOLD),
        )
        try:
            threshold = int(threshold_str)
        except ValueError:
            threshold = AUTO_SYNC_DEFAULT_THRESHOLD

        if threshold <= 0:
            return

        # Find repo root from cwd.
        result = subprocess.run(  # nosec B603, B607
            ["git", "rev-parse", "--show-toplevel"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return
        repo_root = Path(result.stdout.strip())

        # Guard against confused state: the cwd-derived repo_root may point
        # at a different repo than the one containing tracker_root (tests
        # running from the real repo with a fake tracker_root under
        # tmp_path, cross-repo CLI invocations, or stale cwd after chdir).
        # In that case pending_sync_lines would count ops in the WRONG
        # repo — if the real repo has pending ops above the threshold, we
        # would trigger a sync against a tracker_root that does not even
        # live in that repo, and then block for up to 15 minutes waiting
        # for an unrelated .git/PR_PENDING to clear. Skip rather than sync
        # the wrong repo.
        try:
            tracker_root.resolve().relative_to(repo_root.resolve())
        except ValueError:
            return

        # No sync remote, nothing to sync to: the reminder says the changes
        # stay local, rather than every command past the threshold reporting
        # a failed preflight.
        if not remote_configured(repo_root, sync_target(repo_root)[0]):
            return

        lines = pending_sync_lines(repo_root)
        if lines < threshold:
            return

        # Wait for in-flight auto-pr to finish before syncing.
        # auto-pr creates .git/PR_PENDING while polling CI; if we sync
        # and merge while that PR is in flight, dev advances and the
        # feature PR gets a 405 "head behind base branch" on merge.
        git_dir = repo_root / ".git"
        pr_pending = git_dir / "PR_PENDING"
        if pr_pending.exists():
            print(
                "auto-sync: a pull request is in flight: waiting for "
                f"{PR_GATE_DESCRIPTION} to be removed...",
                file=sys.stderr,
            )
            deadline = time.monotonic() + _SYNC_PR_WAIT_TIMEOUT
            while pr_pending.exists() and time.monotonic() < deadline:
                time.sleep(_SYNC_PR_WAIT_INTERVAL)
            if pr_pending.exists():
                print(
                    "auto-sync: timed out waiting for .git/PR_PENDING to be "
                    "removed, skipping sync",
                    file=sys.stderr,
                )
                return
            print(
                "auto-sync: .git/PR_PENDING removed, proceeding with sync",
                file=sys.stderr,
            )

        # Circuit breaker: skip if recent failure
        fail_marker = git_dir / "TRACKER_SYNC_FAILED"
        fail_count = 0
        if fail_marker.exists():
            try:
                parts = fail_marker.read_text().strip().split(":", 1)
                fail_count = int(parts[0]) if len(parts) == 2 else 0
                fail_ts = float(parts[-1])
                elapsed = time.time() - fail_ts
                if elapsed < _SYNC_COOLDOWN_SECONDS:
                    remaining = int(_SYNC_COOLDOWN_SECONDS - elapsed)
                    print(
                        f"auto-sync: circuit breaker open "
                        f"({remaining}s remaining), skipping",
                        file=sys.stderr,
                    )
                    return
                # Cooldown expired — remove marker and retry
                fail_marker.unlink(missing_ok=True)
            except (ValueError, OSError):
                # Corrupt marker — remove and retry
                fail_marker.unlink(missing_ok=True)

        print(
            f"auto-sync: {lines} lines of tracker changes exceed "
            f"threshold ({threshold}), syncing...",
            file=sys.stderr,
        )

        # Check gate state BEFORE preflight to prevent concurrent auto-sync
        # calls from racing.  ``check_sync_gate_held`` returns True only
        # when an OS-level flock holder is present; a stale lock file
        # left from a SIGKILL is silently auto-cleaned (per WI-nutin).
        from hypergumbo_tracker.sync import check_sync_gate_held

        sync_gate = git_dir / "TRACKER_SYNC_PENDING"
        held, holder_msg = check_sync_gate_held(sync_gate)
        if held:
            print(
                f"auto-sync: skipping — {holder_msg}",
                file=sys.stderr,
            )
            return

        pre = preflight_check(repo_root)
        if not pre.ok:
            print(
                f"auto-sync: preflight failed: {pre.error}",
                file=sys.stderr,
            )
            return

        if not pre.changed_files:
            return

        sync_result = do_sync(repo_root=repo_root, preflight=pre)
        if sync_result.success:
            # Clear failure marker on success
            fail_marker.unlink(missing_ok=True)
            print(
                f"auto-sync: synced {sync_result.files_synced} file(s) "
                f"via {sync_result.how()}",
                file=sys.stderr,
            )
            # Collect superseded sibling branches (WI-torug). Dev has just
            # advanced, which is exactly when a sibling becomes redundant.
            #
            # This lives here rather than inside ``do_sync``: litter collection
            # is not part of the transaction do_sync implements, and do_sync's
            # tests pin its ``_git`` calls one-for-one, so an extra fetch there
            # would break them.
            #
            # Running outside the sync gate is safe because the safety property
            # lives in the predicate, not the gate. A concurrent sync pushes ops
            # dev does not yet have, so its branch cannot satisfy "merging
            # changes nothing" and is never a candidate.
            try:
                pruned = prune_superseded_sync_branches(
                    repo_root, dry_run=False,
                )
                if pruned:
                    print(
                        f"auto-sync: closed {len(pruned)} superseded "
                        f"tracker-sync branch(es)",
                        file=sys.stderr,
                    )
            except Exception as exc:
                # The ops are already merged; litter collection must never turn
                # a successful sync into a reported failure.
                print(f"auto-sync: prune skipped ({exc})", file=sys.stderr)
        else:
            # Set failure marker — circuit breaker opens
            new_count = fail_count + 1
            try:
                fail_marker.write_text(f"{new_count}:{time.time()}")
            except OSError:  # pragma: no cover
                pass
            print(
                f"auto-sync: sync failed ({new_count}/"
                f"{_SYNC_MAX_CONSECUTIVE_FAILURES}): {sync_result.error}",
                file=sys.stderr,
            )
            if new_count >= _SYNC_MAX_CONSECUTIVE_FAILURES:
                _escalate_disable_autonomous(repo_root, new_count)
    except Exception as e:
        print(f"auto-sync: unexpected error: {e}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Sync reminder
# ---------------------------------------------------------------------------


def _warn_recover_suppressed(tracker_root: Path) -> None:
    """Report a LEAKED ops-recovery suppression marker on stderr (WI-pohir).

    Wired at the single ``main`` exit so it covers every subcommand at once —
    including ``recover``, ``reconcile`` and ``count-todos``, the three a reader
    reaches for when ops look wrong, and which otherwise say nothing about a
    marker that has switched self-healing off underneath them.

    Printed regardless of exit code, unlike the sync reminder: a ``reconcile``
    that just failed is exactly when knowing self-healing is off changes what
    you do next. Silent unless the marker is genuinely unowned — see
    :func:`journal.recover_suppression_status` for why ownership is asked before
    age, and why nothing here deletes the marker.

    Never raises; a health report must not be able to break the command it
    rides on.
    """
    try:
        from hypergumbo_tracker.journal import recover_suppression_status
        from hypergumbo_tracker.store import _find_git_dir

        git_dir = _find_git_dir(tracker_root.resolve())
        if git_dir is None:
            return
        warning = recover_suppression_status(git_dir).warning()
        if warning is not None:
            print(warning, file=sys.stderr)
    except Exception:  # pragma: no cover - defensive; never break the command
        pass


def _print_sync_reminder(tracker_root: Path | None = None) -> None:
    """Print a short reminder about automatic sync to stderr.

    Called after a command that changed the tracker (``main`` decides), never
    after a read-only one, where it informed nobody. Shows how many tracker
    lines are pending and the auto-sync threshold so agents remember NOT to
    push or sync manually — the tracker handles that automatically when the
    threshold is exceeded. In a repository without the sync remote (the
    config's ``sync.remote``) nothing is synced, so it says instead, in one
    line, that the changes stay local.

    Never raises; silently no-ops if git or pending_sync_lines fails.

    If ``tracker_root`` is provided and the cwd-derived repo_root does not
    contain it, the reminder is suppressed. This avoids printing pending-
    line counts from the WRONG repo when tests or cross-repo CLI
    invocations drive ``tracker_root`` outside the current git repo.
    """
    from hypergumbo_tracker.sync import (
        AUTO_SYNC_DEFAULT_THRESHOLD,
        pending_sync_lines,
        remote_configured,
        sync_target,
    )

    try:
        result = subprocess.run(  # nosec B603, B607
            ["git", "rev-parse", "--show-toplevel"],  # noqa: S607
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return
        repo_root = Path(result.stdout.strip())

        # Guard: skip if tracker_root lives outside repo_root.
        if tracker_root is not None:
            try:
                tracker_root.resolve().relative_to(repo_root.resolve())
            except ValueError:
                return

        threshold_str = os.environ.get(
            "TRACKER_AUTO_SYNC_THRESHOLD",
            str(AUTO_SYNC_DEFAULT_THRESHOLD),
        )
        try:
            threshold = int(threshold_str)
        except ValueError:
            threshold = AUTO_SYNC_DEFAULT_THRESHOLD

        remote, _branch = sync_target(repo_root)
        if not remote_configured(repo_root, remote):
            print(
                f"[tracker] No remote '{remote}' (sync.remote): tracker "
                "changes stay in this clone; auto-sync starts once it exists.",
                file=sys.stderr,
            )
            return
        lines = pending_sync_lines(repo_root)
        print(
            f"[tracker] Auto-sync is AUTOMATIC — do NOT push or sync manually."
            f" {lines} pending line(s), threshold={threshold}.",
            file=sys.stderr,
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Main entry points
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    """Primary CLI entry point."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        raise SystemExit(EXIT_USER_ERROR)
    _use_default_root(args)

    # Commands that don't need TrackerSet.
    # textconv comes FIRST: git calls it once per blob while rendering a diff,
    # so it must stay a pure, fast read with no tracker-set construction.
    if args.command == "textconv":
        raise SystemExit(_cmd_textconv(args))
    if args.command == "init":
        raise SystemExit(_cmd_init(args))
    if args.command == "setup":
        raise SystemExit(_cmd_setup(args))
    if args.command == "migrate":
        raise SystemExit(_cmd_migrate(args))
    if args.command == "recover":
        raise SystemExit(_cmd_recover(args))
    if args.command == "git-hook":
        from hypergumbo_tracker import git_hooks

        raise SystemExit(git_hooks.run_hook([args.hook_name, *args.hook_args]))
    if args.command == "reconcile":
        raise SystemExit(_cmd_reconcile(args))
    if args.command == "sync":
        raise SystemExit(_cmd_sync(args))
    if args.command == "serve" and (args.stop or args.status):
        # --stop and --status don't need TrackerSet, but need tracker_root for PID path
        _require_serve_extra()
        from hypergumbo_tracker.serve import (
            default_pid_path,
            get_server_status,
            stop_server,
        )

        if args.tracker_root:
            tracker_root = Path(args.tracker_root)
        else:
            tracker_root = _find_tracker_root()
        pid_path = default_pid_path(tracker_root)

        if args.stop:
            if stop_server(pid_path):
                print("Server stopped.")
                raise SystemExit(EXIT_SUCCESS)
            print("No running server found.", file=sys.stderr)
            raise SystemExit(EXIT_USER_ERROR)

        # --status
        status = get_server_status(pid_path)
        if getattr(args, "json", False):
            import json
            print(json.dumps(status))
        elif status["running"]:
            print(f"Server running (PID {status['pid']})")
        elif "stale_pid" in status:
            print(f"Not running (stale PID file: {status['stale_pid']})")
        else:
            print("Not running.")
        raise SystemExit(EXIT_SUCCESS)

    # Discover tracker root
    try:
        if args.tracker_root:
            tracker_root = Path(args.tracker_root)
            if not tracker_root.is_dir():
                print(f"error: {tracker_root} is not a directory", file=sys.stderr)
                raise SystemExit(EXIT_USER_ERROR)
        else:
            tracker_root = _find_tracker_root()
    except SystemExit:
        raise

    # Store resolved path for batch command's sub-dispatching
    args.tracker_root_resolved = str(tracker_root)
    _say_when_behind(tracker_root)

    # Create TrackerSet with optional cache
    try:
        config = load_config(tracker_root / "tracker")
        cache_dir = _get_cache_dir(tracker_root)
        ts = TrackerSet(tracker_root, config=config, cache_dir=cache_dir)

        # Wire Cache instances for each tier
        if cache_dir is not None:
            from hypergumbo_tracker.cache import Cache

            caches = {}
            for tier_val, store in ts._tier_stores.items():
                db_path = cache_dir / f"{tier_val.value}.cache.db"
                db_path.parent.mkdir(parents=True, exist_ok=True)
                caches[tier_val] = Cache(store, db_path, tier_val)
            ts.set_caches(caches)
    except Exception as e:
        print(f"error: failed to initialize tracker: {e}", file=sys.stderr)
        raise SystemExit(EXIT_INTERNAL_ERROR) from e

    # Dispatch
    handler_map: dict[str, Any] = {
        "show": _cmd_show,
        "list": _cmd_list,
        "ready": _cmd_ready,
        "log": _cmd_log,
        "add": _cmd_add,
        "update": _cmd_update,
        "discuss": _cmd_discuss,
        "deps": _cmd_deps,
        "lock": _cmd_lock,
        "unlock": _cmd_unlock,
        "freeze": _cmd_freeze,
        "unfreeze": _cmd_unfreeze,
        "repair-drift": _cmd_repair_drift,
        "promote": _cmd_promote,
        "demote": _cmd_demote,
        "stealth": _cmd_stealth,
        "unstealth": _cmd_unstealth,
        "delete": _cmd_delete,
        "validate": _cmd_validate,
        "verify": _cmd_verify,
        "signing": _cmd_signing,
        "keys": _cmd_keys,
        "count-todos": _cmd_count_todos,
        "hash-todos": _cmd_hash_todos,
        "guidance": _cmd_guidance,
        "check-messages": _cmd_check_messages,
        "clusters": _cmd_clusters,
        "priority-trend": _cmd_priority_trend,
        "cache-rebuild": _cmd_cache_rebuild,
        "reconcile-reset": _cmd_reconcile_reset,
        "fork-setup": _cmd_fork_setup,
        "tui": _cmd_tui,
        "batch": _cmd_batch,
        "serve": _cmd_serve,
        "tags": _cmd_tags,
        # Edit-mode message ops (WI-zonur)
        "edit-mode": _cmd_edit_mode,
        "delete-msg": _cmd_delete_msg,
        "undelete-msg": _cmd_undelete_msg,
        "edit-msg-text": _cmd_edit_msg_text,
    }

    handler = handler_map.get(args.command)
    if handler is None:  # pragma: no cover — argparse prevents this
        print(f"error: unknown command {args.command!r}", file=sys.stderr)
        raise SystemExit(EXIT_USER_ERROR)

    try:
        exit_code = handler(args, ts) if args.command not in ("init",) else handler(args)
    except (ItemNotFoundError, AmbiguousPrefixError, ItemExistsError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        raise SystemExit(EXIT_USER_ERROR) from e
    except (
        PersonAuthorityError, LockedFieldError, FrozenItemError, TierMovementError,
        EditModeNotActiveError, SigningError,
    ) as e:
        print(f"error: {e}", file=sys.stderr)
        raise SystemExit(EXIT_USER_ERROR) from e
    except CorruptFileError as e:
        print(f"error: corrupt data: {e}", file=sys.stderr)
        raise SystemExit(EXIT_INTERNAL_ERROR) from e
    except Exception as e:
        print(f"error: {e}", file=sys.stderr)
        raise SystemExit(EXIT_INTERNAL_ERROR) from e

    # `tags` is a hybrid command: bare `tags` (or `tags --count` / `--json`)
    # is read-only enumeration and must not trigger auto-sync, while
    # `tags rename`, `tags describe`, and `tags deprecate` write to the
    # catalog (and rename writes item ops too) and should sync. Gate on
    # the presence of a tags_action.
    is_mutation_tags = (
        args.command == "tags"
        and getattr(args, "tags_action", None) is not None
    )
    mutated = (
        exit_code == EXIT_SUCCESS
        and (args.command in _MUTATION_COMMANDS or is_mutation_tags)
    )
    if mutated and not args.no_auto_sync:
        _maybe_auto_sync(tracker_root)

    if mutated:
        _print_sync_reminder(tracker_root)

    # Last on stderr, so the most consequential line is the one closest to
    # the prompt (WI-pohir). Not gated on exit_code — see the helper docstring.
    _warn_recover_suppressed(tracker_root)

    raise SystemExit(exit_code)


# ---------------------------------------------------------------------------
# Textconv entry point
# ---------------------------------------------------------------------------


def _render_textconv(path: str) -> str:
    """Compile an ops file and return its one-line-per-field text rendering.

    Shared by BOTH textconv entry points — the ``hypergumbo-tracker-textconv``
    console script (:func:`textconv_main`) and the ``textconv`` subcommand
    (:func:`_cmd_textconv`). ADR-0013 documents both surfaces; holding the body
    in one place keeps them from drifting.

    Raises ``SystemExit(1)`` after writing to stderr on a missing or corrupt
    file. Note for callers: git ABORTS a diff whose textconv driver writes
    anything to stderr, so on the success path this must stay silent there.
    """
    filepath = Path(path)
    if not filepath.exists():
        print(f"error: file not found: {path}", file=sys.stderr)
        raise SystemExit(1)

    # Extract ID from filename
    name = filepath.name
    if name.startswith(".") and name.endswith(".ops"):
        item_id = name[1:-4]
    else:
        item_id = name

    try:
        ops = _parse_ops_file(filepath)
        # A blob git hands over for a diff, with no tracker around it: the
        # rendering judges nothing, so no gate (``htrac verify`` does that).
        item = compile_ops(ops, item_id, gate=None)
    except CorruptFileError as e:
        # A textconv driver must NEVER write to stderr or exit non-zero on
        # content it cannot compile: git aborts the ENTIRE diff in that case,
        # so one un-compilable blob anywhere in history breaks `git log -p`
        # for the whole repo.
        #
        # And un-compilable blobs are NORMAL in history, not corruption. An
        # item promoted or demoted between tiers moves its op log file, so the
        # segment of history before the move has ops without their `create`
        # ("Op log has no create op"); a mid-append snapshot can be transiently
        # unparseable too. Degrade to a marker on STDOUT and exit 0 — the same
        # philosophy as scripts/tracker-textconv, which falls back to raw
        # content rather than failing when the package is not installed.
        return f"# {item_id}: op log not compilable at this revision — {e}"

    # Output textconv format
    lines: list[str] = []
    lines.append(f"{item.id}  {item.title}")
    lines.append(f"  status: {item.status}  priority: P{item.priority}  "
                 f"tags: [{', '.join(item.tags)}]")
    lines.append(f"  parent: {item.parent or 'null'}  "
                 f"isbefore: [{', '.join(item.isbefore)}]  "
                 f"pr_ref: {item.pr_ref or 'null'}")
    for k, v in item.fields.items():
        lines.append(f"  fields.{k}: {v}")
    lines.append(f"  discussion: {len(item.discussion)} entries")
    if item.locked_fields:
        lines.append(f"  locked: [{', '.join(sorted(item.locked_fields))}]")
    lines.append(f"  ops: {len(ops)}  updated: {item.updated_at}")

    return "\n".join(lines)


def textconv_main(argv: list[str] | None = None) -> None:
    """``hypergumbo-tracker-textconv`` console-script entry point (ADR-0013).

    Output format:
    <ID>  <title>
      status: <status>  priority: P<N>  tags: [tag1, tag2]
      parent: <parent-ID or null>  isbefore: [ID, ...]  pr_ref: <ref or null>
      fields.<key>: <value>
      discussion: <N> entries
      locked: [field1, field2]
      ops: <N>  updated: <timestamp>
    """
    parser = argparse.ArgumentParser(
        prog="hypergumbo-tracker-textconv",
        description="Git textconv driver for .ops files",
    )
    parser.add_argument("file", help="Path to .ops file")
    args = parser.parse_args(argv)

    print(_render_textconv(args.file))
    raise SystemExit(0)


def _cmd_textconv(args: argparse.Namespace) -> int:
    """``hypergumbo-tracker textconv <FILE>`` — the subcommand ADR-0013 §CLI documents.

    Dispatched EARLY in :func:`main`, before ``TrackerSet`` construction and
    before any auto-sync consideration. Git invokes this once per blob per diff,
    so it must be fast and free of side effects; loading the tracker set would
    make ``git log -p`` quadratic in op-log size for no benefit.
    """
    print(_render_textconv(args.file))
    return 0


# ``main`` already raises ``SystemExit`` for its own exit codes, so the guard
# only needs to invoke it. Without this guard ``python -m hypergumbo_tracker.cli``
# would import the module and exit 0 WITHOUT dispatching, silently breaking
# ``scripts/tracker``'s ``-m`` fallback (taken when the ``hypergumbo-tracker``
# console script is not on ``PATH``), including the reference-transaction
# recovery hook. Exercised by test_cli.py::TestModuleEntrypoint via a real
# subprocess; the guard line itself is unreachable in-process.
if __name__ == "__main__":  # pragma: no cover
    main()
