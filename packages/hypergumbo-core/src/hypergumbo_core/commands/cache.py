# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo cache-status`` and ``hypergumbo cache-clear``.
"""
import argparse
import json
import sys
from pathlib import Path

from ..safety_zones import SafetyZoneViolation, cache_rmtree
from ..schema import READ_VIEW_SCHEMA_VERSION
from .cache_housekeeping import (
    _format_size,
    _get_cache_base,
    _get_dir_size,
    _get_honk_threshold_bytes,
    _list_repo_breakdown,
    _maybe_evict_cache,
    _maybe_honk_cache,
)
from .output import add_schema_envelope


def cmd_cache_status(args: argparse.Namespace) -> int:
    """Show cache status and statistics.

    Reports:
    - Number of cached repo entries
    - Total cache size
    - Cache location

    With ``--per-repo``, additionally lists each top-level repo
    subdirectory with size, state-entry count, and last-used time so
    the user can identify which repo is consuming the cache.

    In text mode it then previews on stderr, removing nothing, what the next
    run's eviction would soft-delete, and at the end emits the honk-threshold
    warning (INV-padum lifecycle policy) if total cache size exceeds the
    configured threshold. The warning goes to stderr so it stands out from the
    routine stdout report and pipes / redirects cleanly.
    """
    import time

    cache_dir = _get_cache_base()
    per_repo = getattr(args, "per_repo", False)
    fmt = getattr(args, "format", "text")

    if args.quiet:
        return 0

    if not cache_dir.exists():
        if fmt == "json":
            print(json.dumps(add_schema_envelope(
                {
                    "cache_dir": str(cache_dir),
                    "total_entries": 0,
                    "total_size_bytes": 0,
                    "entries": [],
                    "honk_threshold_bytes": _get_honk_threshold_bytes(),
                },
                view="cache_status", schema_version=READ_VIEW_SCHEMA_VERSION,
            ), indent=2))
        else:
            print(f"Cache directory: {cache_dir}")
            print("Status: empty (directory does not exist)")
            print("0 entries, 0 B")
        return 0

    # Count entries and compute size
    entries = [d for d in cache_dir.iterdir() if d.is_dir()]
    entry_count = len(entries)
    total_size = _get_dir_size(cache_dir)

    # Find oldest and newest entries
    if entries:
        mtimes = [(d, d.stat().st_mtime) for d in entries]
        oldest = min(mtimes, key=lambda x: x[1])
        newest = max(mtimes, key=lambda x: x[1])
        now = time.time()
        oldest_age = int((now - oldest[1]) / 86400)  # days
        newest_age = int((now - newest[1]) / 86400)
    else:
        oldest_age = newest_age = 0

    if fmt == "json":
        now = time.time()
        rows = _list_repo_breakdown(cache_dir)
        entries_json = [
            {
                "fingerprint": row["fingerprint"],
                "size_bytes": row["size"],
                "entry_count": row["entries"],
                "age_days": int((now - row["last_used"]) / 86400),
            }
            for row in rows
        ]
        print(json.dumps(add_schema_envelope(
            {
                "cache_dir": str(cache_dir),
                "total_entries": entry_count,
                "total_size_bytes": total_size,
                "entries": entries_json,
                "honk_threshold_bytes": _get_honk_threshold_bytes(),
            },
            view="cache_status", schema_version=READ_VIEW_SCHEMA_VERSION,
        ), indent=2))
        _maybe_honk_cache(cache_dir, total_size=total_size)
        return 0

    print(f"Cache directory: {cache_dir}")
    print(f"Entries: {entry_count}")
    print(f"Total size: {_format_size(total_size)}")
    if entries:
        print(f"Age range: {newest_age}-{oldest_age} days")

    if per_repo:
        rows = _list_repo_breakdown(cache_dir)
        print("")
        print("By repo:")
        if not rows:
            print("  (none)")
        else:
            now = time.time()
            for row in rows:
                age_days = int((now - row["last_used"]) / 86400)
                if age_days <= 0:
                    age_label = "today"
                elif age_days == 1:
                    age_label = "1 day ago"
                else:
                    age_label = f"{age_days} days ago"
                print(
                    f"  {row['fingerprint']:<20} "
                    f"{_format_size(row['size']):>10}   "
                    f"{row['entries']:>3} entries   "
                    f"(last used: {age_label})"
                )

    # PREVIEW ONLY (WI-sidin). cache-status is a report, and a report must not
    # mutate what it reports on — a user running it to decide whether to prune
    # would otherwise find the decision already taken. dry_run shows the set the
    # next real run would reclaim.
    _maybe_evict_cache(cache_dir, dry_run=True)
    _maybe_honk_cache(cache_dir, total_size=total_size)

    return 0


def cmd_cache_clear(args: argparse.Namespace) -> int:
    """Clear the hypergumbo cache.

    Options:
    - --older-than N: Only remove entries older than N days
    - --dry-run: Show what would be deleted without deleting
    - --repo FINGERPRINT: Restrict deletion to one repo's subtree
    - --keep-latest N: Within --repo, keep the N most recently used
      state-hash subdirs under ``results/`` (INV-padum: targeted prune).
    """
    import time

    cache_dir = _get_cache_base()
    repo = getattr(args, "repo", None)
    keep_latest = getattr(args, "keep_latest", None)

    if keep_latest is not None and repo is None:
        print(
            "Error: --keep-latest requires --repo to scope which repo to prune.",
            file=sys.stderr,
        )
        return 2

    if not cache_dir.exists():
        if not args.quiet:
            print(f"Cache directory does not exist: {cache_dir}")
        return 0

    if repo is not None:
        return _cache_clear_repo(args, cache_dir, repo, keep_latest)

    entries = [d for d in cache_dir.iterdir() if d.is_dir()]
    if not entries:
        if not args.quiet:
            print("Cache is already empty.")
        return 0

    # Filter by age if --older-than is specified
    if args.older_than is not None:
        cutoff = time.time() - (args.older_than * 24 * 60 * 60)
        entries = [d for d in entries if d.stat().st_mtime < cutoff]

    if not entries:
        if not args.quiet:
            print(f"No entries older than {args.older_than} days found.")
        return 0

    total_size = sum(_get_dir_size(e) for e in entries)

    if args.dry_run:
        if not args.quiet:
            print(f"Would delete {len(entries)} entries ({_format_size(total_size)})")
            for entry in entries:
                print(f"  {entry.name}")
        return 0

    # Delete entries
    deleted_count = 0
    for entry in entries:
        # A refusal (an entry that is a symlink out of the cache) is skipped
        # like an OSError; it is a RuntimeError, so it needs naming.
        try:
            cache_rmtree(entry, zone_root=cache_dir)
            deleted_count += 1
        except (OSError, SafetyZoneViolation) as e:
            if not args.quiet:
                print(f"Warning: Could not delete {entry}: {e}")

    if not args.quiet:
        print(f"Deleted {deleted_count} entries ({_format_size(total_size)})")

    return 0


def _cache_clear_repo(
    args: argparse.Namespace,
    cache_dir: Path,
    repo: str,
    keep_latest: int | None,
) -> int:
    """Per-repo cache prune helper for ``cache-clear --repo``.

    Two modes:
    - ``keep_latest is None``: delete the entire repo subdir.
    - ``keep_latest is not None``: delete all but the N most recent
      state-hash subdirs under ``<repo>/results/``.

    Either mode honors ``--dry-run`` and ``--quiet``.
    """
    # ``--repo`` names a cache SUBDIRECTORY, never a filesystem path. Refuse
    # anything path-shaped before it reaches ``cache_dir / repo``, because
    # that join silently discards ``cache_dir`` when ``repo`` is absolute and
    # ``..`` traverses out of it — and ``is_dir()`` tests existence rather
    # than containment, so ``cache-clear --repo /path/to/work`` would
    # recursively delete that directory and report it as a routine eviction.
    #
    # This is the usable-error boundary; ``cache_rmtree``'s safety-zone check
    # is the backstop that catches any future caller bypassing this one.
    # Enumerating what is PERMITTED (a single plain component) rather than
    # blocklisting what is dangerous — a blocklist here would need to keep up
    # with every separator and traversal spelling the platform accepts.
    if repo != Path(repo).name or repo in {"", ".", ".."}:
        print(
            f"hypergumbo: --repo takes a cache entry name, not a path: {repo!r}\n"
            f"           run 'hypergumbo cache-status --per-repo' to see the names.",
            file=sys.stderr,
        )
        return 2

    repo_dir = cache_dir / repo
    if not repo_dir.is_dir():
        if not args.quiet:
            print(f"No cache entries for repo {repo}")
        return 0

    if keep_latest is None:
        size = _get_dir_size(repo_dir)
        if args.dry_run:
            if not args.quiet:
                print(
                    f"Would delete repo {repo} ({_format_size(size)})"
                )
            return 0
        cache_rmtree(repo_dir, zone_root=cache_dir)
        if not args.quiet:
            print(f"Deleted repo {repo} ({_format_size(size)})")
        return 0

    results_dir = repo_dir / "results"
    if not results_dir.is_dir():
        if not args.quiet:
            print(f"No results entries for repo {repo}")
        return 0

    state_dirs = [d for d in results_dir.iterdir() if d.is_dir()]
    state_dirs.sort(key=lambda d: d.stat().st_mtime, reverse=True)
    to_keep = state_dirs[:keep_latest]
    to_delete = state_dirs[keep_latest:]
    if not to_delete:
        if not args.quiet:
            print(
                f"Repo {repo} has {len(state_dirs)} entries; "
                f"nothing to prune (keep-latest={keep_latest})."
            )
        return 0

    total_size = sum(_get_dir_size(d) for d in to_delete)

    if args.dry_run:
        if not args.quiet:
            print(
                f"Would delete {len(to_delete)} entries from repo {repo} "
                f"({_format_size(total_size)}); keeping {len(to_keep)}."
            )
            for d in to_delete:
                print(f"  {d.name}")
        return 0

    deleted = 0
    for d in to_delete:
        try:
            cache_rmtree(d, zone_root=cache_dir)
            deleted += 1
        except (OSError, SafetyZoneViolation) as e:
            if not args.quiet:
                print(
                    f"Warning: Could not delete {d}: {e}", file=sys.stderr
                )

    if not args.quiet:
        print(
            f"Deleted {deleted} entries from repo {repo} "
            f"({_format_size(total_size)}); kept {len(to_keep)}."
        )
    return 0
