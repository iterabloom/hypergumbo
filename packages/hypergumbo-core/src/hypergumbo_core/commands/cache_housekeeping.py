# SPDX-License-Identifier: AGPL-3.0-or-later
"""The size of the on-disk cache, and what keeps it bounded.

After a survey ``_housekeep_cache`` evicts stale entries (``_maybe_evict_cache``)
and then warns when the cache is still large (``_maybe_honk_cache``). An evicted
entry is soft-deleted: its survey and its sketches are archived in two folders
with separate caps, which ``_prune_soft_deleted`` enforces.
"""
import os
import sys
from collections.abc import Collection
from pathlib import Path
from typing import Any, Iterable

from ..safety_zones import (
    cache_mkdir,
    cache_rename,
    cache_rmtree,
    cache_unlink,
    cache_write_zip,
)


def _get_cache_base() -> Path:
    """Get the hypergumbo cache base directory.

    Uses the same XDG-compliant path as sketch_embeddings.
    """
    from ..sketch_embeddings import _get_xdg_cache_base

    return _get_xdg_cache_base()


def _format_size(size_bytes: int) -> str:
    """Format bytes into human-readable size."""
    for unit in ["B", "KB", "MB", "GB"]:
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes /= 1024
    return f"{size_bytes:.1f} TB"  # pragma: no cover - TB-scale caches extremely rare


def _get_dir_size(path: Path) -> int:
    """Get total size of a directory in bytes."""
    total = 0
    try:
        for entry in path.rglob("*"):
            if entry.is_file():
                try:
                    total += entry.stat().st_size
                except (OSError, PermissionError):  # pragma: no cover
                    pass  # pragma: no cover
    except (OSError, PermissionError):  # pragma: no cover
        pass  # pragma: no cover
    return total


_DEFAULT_HONK_GB = 1.0


def _get_honk_threshold_bytes() -> float | None:
    """Cache honk-threshold in bytes (INV-padum lifecycle policy).

    Reads ``HYPERGUMBO_CACHE_HONK_GB``. Default 1.0 GiB.

    Returns:
        Threshold in bytes, or ``None`` when the user has silenced the
        warning (env var ``0``, ``off``, ``none``, ``false``, empty string,
        or a non-positive numeric value).

    Malformed env values fall back to the default with a UserWarning so
    a typo can't crash any CLI surface that calls this on the hot path.
    """
    raw = os.environ.get("HYPERGUMBO_CACHE_HONK_GB")
    if raw is None:
        return _DEFAULT_HONK_GB * (1024 ** 3)
    raw_stripped = raw.strip().lower()
    if raw_stripped in ("", "0", "off", "none", "false"):
        return None
    try:
        value = float(raw_stripped)
    except ValueError:
        import warnings
        warnings.warn(
            f"Invalid HYPERGUMBO_CACHE_HONK_GB={raw!r}; "
            f"falling back to {_DEFAULT_HONK_GB} GB.",
            stacklevel=2,
        )
        return _DEFAULT_HONK_GB * (1024 ** 3)
    if value <= 0:
        return None
    return value * (1024 ** 3)


_DEFAULT_CACHE_MAX_GB = 5.0
_DEFAULT_SOFT_DELETE_SURVEYS_GB = 2.0
_DEFAULT_SOFT_DELETE_SKETCHES_GB = 0.5
_EVICTION_GRACE_SECONDS = 3600.0
_EVICTION_SCRATCH_PREFIX = ".evicting-"
_SOFT_DELETE_SURVEYS_DIR = "soft-deleted-surveys"
_SOFT_DELETE_SKETCHES_DIR = "soft-deleted-sketches"
_ARCHIVE_PARTIAL_SUFFIX = ".partial"

# The one heavy artifact in a cache entry: survey.json is nearly all of an
# entry's bytes. Everything else in the entry (sketch markdown, the
# 4k/16k/64k tier previews, per-route handler slices) is a sliver. That
# asymmetry is why soft-deleted surveys and soft-deleted sketches are separate
# folders with separate caps: keeping every sketch ever evicted costs almost
# nothing, while keeping every survey is the whole disk problem again.
_SURVEY_ARTIFACT_NAMES = frozenset({"survey.json", "survey.json.gz"})


def _env_gb_to_bytes(var: str, default_gb: float) -> float | None:
    """Read a GiB-valued env knob. ``None`` means the user disabled it.

    Shared by the eviction cap and both soft-delete caps so the disable
    spellings (``0`` / ``off`` / ``none`` / ``false`` / empty) and the
    malformed-value behaviour cannot drift apart between them.

    Malformed values fall back to the DEFAULT with a warning rather than to
    "disabled". This runs on the hot path and a typo must not crash a run; of
    the two failure modes, the default's is visible and re-runnable, while
    silently disabling would resume unbounded growth with nobody informed.
    """
    raw = os.environ.get(var)
    if raw is None:
        return default_gb * (1024 ** 3)
    raw_stripped = raw.strip().lower()
    if raw_stripped in ("", "0", "off", "none", "false"):
        return None
    try:
        value = float(raw_stripped)
    except ValueError:
        import warnings
        warnings.warn(
            f"Invalid {var}={raw!r}; falling back to {default_gb} GB.",
            stacklevel=2,
        )
        return default_gb * (1024 ** 3)
    if value <= 0:
        return None
    return value * (1024 ** 3)


def _get_cache_max_bytes() -> float | None:
    """Live-cache cap (WI-sidin). ``HYPERGUMBO_CACHE_MAX_GB``, default 5.0 GiB.

    DELIBERATELY A SEPARATE KNOB FROM ``HYPERGUMBO_CACHE_HONK_GB``, which is the
    *notice* threshold. The two say different things and reading either as the
    other is wrong in both directions: a user who silenced the notice asked for
    quiet, not for their disk to keep filling; a user who disabled eviction
    still deserves to be told the cache is large. One shared variable would
    also let a cosmetic preference authorise deletion.
    """
    return _env_gb_to_bytes("HYPERGUMBO_CACHE_MAX_GB", _DEFAULT_CACHE_MAX_GB)


def _get_soft_delete_caps() -> dict[str, float | None]:
    """Caps for the two soft-delete folders, keyed by folder name."""
    return {
        _SOFT_DELETE_SURVEYS_DIR: _env_gb_to_bytes(
            "HYPERGUMBO_SOFT_DELETE_SURVEYS_GB", _DEFAULT_SOFT_DELETE_SURVEYS_GB
        ),
        _SOFT_DELETE_SKETCHES_DIR: _env_gb_to_bytes(
            "HYPERGUMBO_SOFT_DELETE_SKETCHES_GB",
            _DEFAULT_SOFT_DELETE_SKETCHES_GB,
        ),
    }


def _collect_evictable_entries(
    cache_dir: Path,
) -> tuple[list[dict[str, Any]], list[Path]]:
    """Enumerate whole cache entries, and separately any crash residue.

    Returns ``(entries, residue)`` where each entry row describes one
    ``<repo>/results/<state_hash>/`` directory with ``path``, ``size``,
    ``last_used`` and ``repo``.

    THE LAYOUT CHECK IS THE SAFETY MECHANISM, not a tidiness measure. Automatic
    reclamation is admissible here only because everything the tool writes
    under this root is derived and regenerable — so anything that does NOT
    match the tool's own layout is, by definition, not something this code put
    there and not something it may touch. A directory with no ``results/``
    child, a loose file, another program's folder: all skipped. The two
    soft-delete folders are skipped by the same rule, since neither has a
    ``results/`` child.

    Symlinks are skipped rather than followed. A symlinked state-hash directory
    is the one shape that turns "reclaim a cache entry" into "destroy whatever
    it points at", and it is not ours to reclaim in any case.
    """
    entries: list[dict[str, Any]] = []
    residue: list[Path] = []
    try:
        repo_dirs = sorted(cache_dir.iterdir())
    except OSError:  # pragma: no cover - unreadable cache root
        return entries, residue  # pragma: no cover
    for repo_dir in repo_dirs:
        if repo_dir.is_symlink() or not repo_dir.is_dir():
            continue
        results_dir = repo_dir / "results"
        if results_dir.is_symlink() or not results_dir.is_dir():
            continue
        for state_dir in sorted(results_dir.iterdir()):
            if state_dir.is_symlink() or not state_dir.is_dir():
                continue
            if state_dir.name.startswith(_EVICTION_SCRATCH_PREFIX):
                # Residue from an eviction interrupted after the rename but
                # before the delete. It can never be read as a cache hit (the
                # name matches no state hash), but it must not leak either.
                residue.append(state_dir)
                continue
            size, last_used, files = _entry_contents(state_dir)
            if not files:
                # A folder with no file in it: nothing to reclaim, and not
                # an entry a repository's "newest" may be (WI-dojot).
                continue
            entries.append({
                "path": state_dir,
                "repo": repo_dir.name,
                "size": size,
                "last_used": last_used,
            })
    return entries, residue


def _entry_contents(state_dir: Path) -> tuple[int, float, int]:
    """One entry's size in bytes, when it was last written, and its file count.

    "Last written" is the newest time of anything in the entry, the entry's
    own folder included. The folder's time alone changes only when something
    is added to it or taken from it: a survey written into an analyzer folder
    that already existed left it where it was, hours old (WI-dojot).
    """
    size = 0
    newest = 0.0
    files = 0
    try:
        for path in [state_dir, *state_dir.rglob("*")]:
            try:
                stat = path.lstat()
            except OSError:  # pragma: no cover - raced deletion
                continue  # pragma: no cover
            newest = max(newest, stat.st_mtime)
            if path.is_file() and not path.is_symlink():
                size += stat.st_size
                files += 1
    except OSError:  # pragma: no cover - unreadable entry
        pass  # pragma: no cover
    return size, newest, files


def _cache_entries_of(paths: Iterable[Path], cache_dir: Path) -> set[Path]:
    """The cache entries (``<repo>/results/<state>/``) that hold any of ``paths``."""
    entries: set[Path] = set()
    for path in paths:
        try:
            parts = Path(path).resolve().relative_to(cache_dir.resolve()).parts
        except ValueError:
            continue
        if len(parts) > 3 and parts[1] == "results":
            entries.add(cache_dir / parts[0] / "results" / parts[2])
    return entries


def _archive_entry(entry_path: Path, repo: str, cache_dir: Path) -> bool:
    """Soft-delete one cache entry: zip it into the two folders, then remove it.

    Returns True when this process moved the entry out of the live cache, False
    when a concurrent run got there first.

    WHY SOFT DELETE RATHER THAN ``rm``. The cache lives under the user's
    ``$HOME``, and an automatic irreversible delete there is a different kind
    of act from bounding a cache. Compression makes reversibility nearly free:
    deflate level 6 shrinks a JSON-heavy entry to a small fraction of its size
    in seconds, a cost that sits inside a run that already took minutes.

    WHY TWO FOLDERS. ``survey.json`` is nearly all of an entry; everything
    else — sketch markdown, tier previews, handler slices — is a sliver. Splitting them
    lets sketches, which are cheap and human-readable, be retained far longer
    than the surveys that are the actual disk problem.

    ORDERING IS THE CRASH-SAFETY ARGUMENT. Archives are written to a
    ``.partial`` name and renamed into place BEFORE the original is touched, so
    every interruption point is safe: during zipping, partial archives and an
    intact entry (the partial is overwritten next run); after zipping, complete
    archives and an intact entry (re-evicted next run, archives overwritten);
    after the entry is renamed to the ``.evicting-`` scratch name, residue that
    can never be read as a cache hit and is reclaimed next run. At no point can
    a half-deleted directory sit at its state-hash name and serve a truncated
    survey as a cache hit.

    TWO RUNS AT ONCE (INV-durin). Nothing serialises evictors: two runs that
    finish together over the cap collect the same candidates, and the loser
    meets a path the winner already archived and removed. So each run writes
    its own ``.partial`` (the pid is in the name; one run must never publish
    another's half-written file), and a ``FileNotFoundError`` at the zip or at
    the entry's rename means the other run got there first: this one stops on
    that entry, with nothing to undo, and its stale partial is swept by
    :func:`_prune_soft_deleted`. It returns False so the caller does not report
    the other run's eviction as its own. One at a partial's publication skips
    that archive and still removes the entry.
    """
    stem = f"{repo}__{entry_path.name}"
    files = [f for f in sorted(entry_path.rglob("*")) if f.is_file()]
    groups: dict[str, list[Path]] = {
        _SOFT_DELETE_SURVEYS_DIR: [
            f for f in files if f.name in _SURVEY_ARTIFACT_NAMES
        ],
        _SOFT_DELETE_SKETCHES_DIR: [
            f for f in files if f.name not in _SURVEY_ARTIFACT_NAMES
        ],
    }
    staged: list[tuple[Path, Path]] = []
    for folder, members in groups.items():
        if not members:
            continue
        dest_dir = cache_dir / folder
        cache_mkdir(dest_dir, parents=True, exist_ok=True)
        final = dest_dir / f"{stem}.zip"
        partial = dest_dir / f"{stem}.zip.{os.getpid()}{_ARCHIVE_PARTIAL_SUFFIX}"
        # Through the zone wrapper, never a bare ZipFile here: the discipline
        # gate matches fs-write primitives by NAME, and it is right to — a
        # syntactic check cannot tell a path-backed ZipFile from an in-memory
        # one, and the wrapper is what makes the zone-barrier sanitizer apply.
        try:
            cache_write_zip(partial, entry_path, members, zone_root=cache_dir)
        except FileNotFoundError:
            return False  # a concurrent evictor removed the entry mid-zip
        staged.append((partial, final))
    for partial, final in staged:
        try:
            cache_rename(partial, final, zone_root=cache_dir)
        except FileNotFoundError:
            continue  # our partial was swept as stale by a concurrent run

    scratch = entry_path.parent / (_EVICTION_SCRATCH_PREFIX + entry_path.name)
    if scratch.exists():  # pragma: no cover - prior residue at the same name
        cache_rmtree(scratch, zone_root=cache_dir, missing_ok=True)  # pragma: no cover
    try:
        cache_rename(entry_path, scratch, zone_root=cache_dir)
    except FileNotFoundError:
        return False  # a concurrent evictor already moved it away
    # A peer may sweep our scratch dir as residue while we remove it.
    cache_rmtree(scratch, zone_root=cache_dir, missing_ok=True)
    return True


def _prune_soft_deleted(cache_dir: Path, *, dry_run: bool = False) -> int:
    """Bound each soft-delete folder, oldest archive first. Returns bytes freed.

    THIS IS THE HARD DELETE, and it is the reason soft-delete is a real policy
    rather than a way of deferring the disk problem. An archive that is
    never removed is still growth. What soft-delete buys is a window in which an
    eviction can be undone, not immortality — so each folder has its own cap and
    the oldest archives leave first.

    Stale ``.partial`` files (a run interrupted mid-zip) are removed here too;
    they are incomplete by construction and no consumer can use them.
    """
    caps = _get_soft_delete_caps()
    freed = 0
    for folder, cap in caps.items():
        dest_dir = cache_dir / folder
        if dest_dir.is_symlink() or not dest_dir.is_dir():
            continue
        archives: list[tuple[float, int, Path]] = []
        for item in sorted(dest_dir.iterdir()):
            if item.is_symlink() or not item.is_file():
                continue
            if item.name.endswith(_ARCHIVE_PARTIAL_SUFFIX):
                freed += item.stat().st_size
                if not dry_run:
                    cache_unlink(item, zone_root=cache_dir)
                continue
            if not item.name.endswith(".zip"):
                continue
            stat = item.stat()
            archives.append((stat.st_mtime, stat.st_size, item))
        if cap is None:
            continue
        total = sum(size for _, size, _ in archives)
        archives.sort(key=lambda row: row[0])
        for _mtime, size, path in archives:
            if total <= cap:
                break
            if not dry_run:
                cache_unlink(path, zone_root=cache_dir)
            total -= size
            freed += size
    return freed


def _housekeep_cache(cache_base: Path, keep: Collection[Path] = ()) -> None:
    """End-of-run cache bounding (WI-sidin) and size notice.

    ``keep``: the entries the run has just written, which it never evicts.

    Housekeeping never fails a finished run (INV-durin): by the time this is
    called every artifact is written, so an exception here -- a race with a
    concurrent evictor, a permissions change under ``~/.cache`` -- is reported
    on stderr and the command still exits 0.
    """
    try:
        _maybe_evict_cache(cache_base, keep=keep)
        _maybe_honk_cache(cache_base)
    except Exception as exc:  # best-effort by contract (INV-durin)
        print(f"Warning: cache housekeeping skipped: {exc}", file=sys.stderr)


def _maybe_evict_cache(
    cache_dir: Path,
    *,
    dry_run: bool = False,
    quiet: bool = False,
    keep: Collection[Path] = (),
) -> int:
    """Bound the cache by soft-deleting least-recently-used entries (WI-sidin).

    Returns the number of bytes reclaimed from the LIVE cache (or that would
    be, under ``dry_run``). Evicted entries are not destroyed — they are zipped
    into ``soft-deleted-surveys/`` and ``soft-deleted-sketches/``, which are
    themselves bounded by :func:`_prune_soft_deleted`.

    Why it exists: the state hash is whole-tree, so an actively-edited repo
    misses on nearly every run and mints another entry of hundreds of MB.
    Without eviction nothing removes them, and the size notice alone does not
    bound the cache.

    THREE THINGS IT REFUSES TO DO, each because the cache lives in the user's
    home directory:

    1. **Never the newest entry of a repo.** Eviction may leave the cache OVER
       the cap; it may not leave a repo with nothing. Dropping the warm entry
       to satisfy a byte budget makes the next run slower for no gain, and
       reads as corruption rather than policy.
    2. **Never a recently-written entry.** An entry is as recent as the
       newest thing in it (:func:`_entry_contents`), so a survey being
       written is the last candidate. The grace period is the second line:
       reclaiming a directory another process is mid-write into breaks THAT
       run, far from here. A read does not count: an entry read every day is
       ranked by when it was last written.
    2a. **Never an entry in ``keep``**: the ones the calling run has just
       written, whatever the times say.
    3. **Never anything that is not ours** — see the layout filter in
       :func:`_collect_evictable_entries`.

    And one thing it must always do: SAY WHAT IT MOVED, naming the knob and the
    fact that the data is recoverable. A cache that reclaims silently gets
    blamed for the next unrelated cold run.
    """
    import time

    cap = _get_cache_max_bytes()
    if cap is None:
        return 0
    if not cache_dir.exists():
        return 0

    entries, residue = _collect_evictable_entries(cache_dir)
    total = sum(int(e["size"]) for e in entries)
    total += sum(_get_dir_size(p) for p in residue)

    newest_per_repo: dict[str, float] = {}
    for entry in entries:
        repo = str(entry["repo"])
        stamp = float(entry["last_used"])
        if stamp > newest_per_repo.get(repo, float("-inf")):
            newest_per_repo[repo] = stamp
    now = time.time()
    kept = {Path(p) for p in keep}
    candidates = [
        e for e in entries
        if float(e["last_used"]) != newest_per_repo[str(e["repo"])]
        and (now - float(e["last_used"])) > _EVICTION_GRACE_SECONDS
        and e["path"] not in kept
    ]
    candidates.sort(key=lambda e: float(e["last_used"]))

    reclaimed = 0
    evicted = 0
    # ``gone`` drives the cap check; ``reclaimed`` / ``evicted`` are what THIS
    # run soft-deleted, which is all the summary may claim (INV-durin).
    gone = 0
    # Residue is already-orphaned data that only still occupies disk, so no
    # policy question arises and nothing is worth archiving. It counts toward
    # the cap but not toward the summary: it is hard-deleted, not recoverable,
    # and it may be a peer's in-flight scratch that the peer reports.
    for path in residue:
        size = _get_dir_size(path)
        if not dry_run:
            cache_rmtree(path, zone_root=cache_dir, missing_ok=True)
        gone += size

    for entry in candidates:
        if total - gone <= cap:
            break
        gone += int(entry["size"])
        if not dry_run and not _archive_entry(
            Path(entry["path"]), str(entry["repo"]), cache_dir
        ):
            continue
        reclaimed += int(entry["size"])
        evicted += 1

    hard_freed = _prune_soft_deleted(cache_dir, dry_run=dry_run)

    if reclaimed and not quiet:
        verb = "Would soft-delete" if dry_run else "Soft-deleted"
        cap_gb = cap / (1024 ** 3)
        lines = [
            f"🧹 {verb} {_format_size(reclaimed)} from the hypergumbo cache "
            f"({evicted} stale {'entry' if evicted == 1 else 'entries'}, "
            f"cap {cap_gb:.1f} GB).",
            f"    Recoverable (zipped) under {cache_dir}/"
            f"{_SOFT_DELETE_SURVEYS_DIR}/ and /{_SOFT_DELETE_SKETCHES_DIR}/",
            "    Tune or disable: HYPERGUMBO_CACHE_MAX_GB=<N>   (0 disables)",
        ]
        if hard_freed:
            lines.insert(1, (
                f"    Also removed {_format_size(hard_freed)} of soft-deleted "
                f"archives past their own caps."
            ))
        print("\n".join(lines), file=sys.stderr)
    return reclaimed


def _list_repo_breakdown(cache_dir: Path) -> list[dict[str, Any]]:
    """Per-repo cache breakdown, sorted by size descending.

    Each row carries ``fingerprint`` (top-level subdir name), ``size``
    (bytes), ``entries`` (count of state-hash subdirs under ``results/``),
    and ``last_used`` (mtime of the repo subdir).
    """
    rows: list[dict[str, Any]] = []
    for entry in cache_dir.iterdir():
        if not entry.is_dir():
            continue
        results_dir = entry / "results"
        entry_count = 0
        if results_dir.is_dir():
            entry_count = sum(1 for s in results_dir.iterdir() if s.is_dir())
        size = _get_dir_size(entry)
        try:
            mtime = entry.stat().st_mtime
        except OSError:  # pragma: no cover
            mtime = 0.0  # pragma: no cover
        rows.append({
            "fingerprint": entry.name,
            "size": size,
            "entries": entry_count,
            "last_used": mtime,
        })
    rows.sort(key=lambda r: r["size"], reverse=True)
    return rows


def _maybe_honk_cache(
    cache_dir: Path, total_size: int | None = None
) -> None:
    """Emit the INV-padum cache honk to stderr when threshold exceeded.

    No-op when the user has silenced via ``HYPERGUMBO_CACHE_HONK_GB=0``,
    the cache directory does not exist, or total size is below threshold.
    The honk identifies the top consumer and lists the actionable next
    steps (inspect / prune / configure) so the user can decide whether
    to retain or prune without leaving the terminal.
    """
    threshold = _get_honk_threshold_bytes()
    if threshold is None:
        return
    if not cache_dir.exists():
        return
    if total_size is None:
        total_size = _get_dir_size(cache_dir)
    if total_size < threshold:
        return
    rows = _list_repo_breakdown(cache_dir)
    threshold_gb = threshold / (1024 ** 3)
    lines = [
        f"⚠  HG cache is {_format_size(total_size)} "
        f"(threshold: {threshold_gb:.1f} GB)",
    ]
    if rows:
        top = rows[0]
        lines.append(
            f"    Top consumer: {top['fingerprint']} "
            f"({_format_size(top['size'])}, {top['entries']} entries)"
        )
    lines.append("    Inspect:   hypergumbo cache-status --per-repo")
    lines.append(
        "    Prune:     hypergumbo cache-clear --repo <id> --keep-latest 5"
    )
    lines.append(
        "    Configure: HYPERGUMBO_CACHE_HONK_GB=<N>   (0 silences)"
    )
    print("\n".join(lines), file=sys.stderr)
