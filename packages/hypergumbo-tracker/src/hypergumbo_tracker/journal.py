# SPDX-License-Identifier: MPL-2.0
"""Out-of-repo write-ahead journal for tracker ops — the durability substrate.

Pending tracker ops live in the git working tree (``.agent/.../.ops/``) until
auto-sync commits and pushes them. That makes them collateral for any
working-tree-destroying command — ``git reset --hard``, ``git checkout`` to a
stale base, ``git clean -fd``. Hardening one path at a time (auto-pr's rebase,
auto-sync's cleanup) leaves every other path exposed (history: WI-buhov,
INV-dalup, INV-lovih). This module closes the whole class structurally instead:
every op is mirror-appended to a journal at a location **git cannot see**
(``<journal-root>/<repo-id>/``; the root follows the config's ``paths.state_dir``,
see ``user_state``: ``$XDG_STATE_HOME/hypergumbo-tracker/journal`` for the built-in
defaults, ``~/hypergumbo_lab_notebook/tracker-ops-journal`` for a config without
the key), so there is no in-repo git command that can lose it. The journal is the durable write-ahead
log; the working-tree ``.ops`` files are a derived cache that :func:`recover`
rebuilds by op-block union.

Design properties:

* **Structural, not a rule.** The journal root is outside every git working
  tree, so the op *data* survives any working-tree git command — empirically
  ``reset --hard``, ``checkout``, ``clean -fdx``, even ``rm -rf .git``. For the
  common vectors (``reset --hard`` / ``checkout`` / ``clean``) ``.git`` survives,
  so ``tracker reconcile`` runs directly (``tracker recover`` is the
  deprecated journal-only half of it). After ``rm -rf .git`` the *data* is still
  safe under the journal root, but ``recover`` (which locates the repo via
  ``.git``) can't auto-run until the repo is re-init'd / re-cloned — the journal
  is keyed by the toplevel's absolute path, so recovery is then a one-liner.
* **Rides the existing lock.** The write happens inside ``Store``'s existing
  per-file flock critical section, so it adds no new lock and is atomic with the
  in-repo append.
* **Best-effort, never fatal.** A journal failure (unwritable ``$HOME``, full
  disk) degrades silently — the in-repo ``.ops`` write is still the primary
  record, so a mutation never fails because the safety net did.
* **Per-clone keyed.** ``<repo-id>`` is ``sha256(abspath(toplevel))[:12]`` so
  multiple clones of the same remote get distinct journals (no cross-clone op
  bleed).

**Only what is pending comes back.** The journal is never emptied, so it also
holds every op that was merged long ago. A branch cut before a merge lacks those
ops because it is older, not because a command dropped them, and writing them
into it leaves tracker changes that nobody made and that block ``git rebase`` and
``git checkout``. So :func:`recover` leaves a file alone when every op it lacks is
in the sync target (:func:`_merged_ops`). When one of them is not, the file gets
all it lacks: a note is of no use without the item it was made on.

Recovery uses an **op-block** union (:func:`_union_op_blocks`) — it dedups whole
ops (the semantic unit of an append-only ``.ops`` log) rather than individual
lines. For the current format this is *equivalent* to a line-level union:
``store._serialize_op`` stamps a per-op ``# <nonce>`` comment on every non-empty
line (with scalar folding disabled via ``width=sys.maxsize``), so every line is
unique to its op and a line-level dedup never collides. Op-block is chosen as
the canonical restore primitive so the journal restore (:func:`recover`) and
``do_sync``'s ``sync._union_restore_ops`` share *one* implementation — not
because the line-level union corrupts the real format (it does not). The bash
``do_merge`` restorer (``_ops_union_restore_file`` in
``scripts/lib/forgejo-api.sh``) uses a line-level ``awk`` union, which is
equivalent for the current format for the same reason. The journal is the
durable source the Python restorers read from.

The module also owns the recovery-suppression lock (WI-pohir, WI-gokuv):
``do_sync`` and ``auto-pr`` hold an flock on ``.git/tracker-recover-disabled``
(:class:`RecoverSuppressionLock`) during their own git operations, so the
recovery git hooks (``git_hooks``) skip :func:`recover` and cannot restore an
uncommitted op as an untracked file mid-merge. Those hooks are what restores
ops automatically; the package writes them only when ``htrac setup`` is asked
to (``setup.install_recovery_hooks``). Because it is a lock rather than a flag, a killed
holder releases it; :func:`recover_suppression_status` reports whether
suppression is live, and whether it is orphaned, for the CLI warning.
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import re
import subprocess  # nosec B404 -- git, to read the sync target
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, TextIO

from .user_state import default_journal_root

#: Env override for the journal root — used by tests and to relocate the WAL.
JOURNAL_ROOT_ENV = "HYPERGUMBO_TRACKER_JOURNAL_ROOT"


@dataclass
class RecoverResult:
    """Outcome of a :func:`recover` pass.

    ``restored`` holds the repo-relative paths of ``.ops`` files that were
    rewritten (recreated or op-block-union-extended); an empty list means the
    worktree already matched the journal.
    """

    journal_dir: Path
    restored: list[str] = field(default_factory=list)


def journal_root(state_dir: str | None = None) -> Path:
    """Return the journal root directory.

    Honors the :data:`JOURNAL_ROOT_ENV` override (tests, relocation); otherwise
    the root for the config's ``paths.state_dir`` (``state_dir``; None, the
    key's absence, is ``~/hypergumbo_lab_notebook/tracker-ops-journal``).
    """
    override = os.environ.get(JOURNAL_ROOT_ENV)
    if override:
        return Path(override)
    return default_journal_root(state_dir)


def _repo_id(repo_root: Path) -> str:
    """Stable 12-hex id for a repo toplevel (distinct per absolute path)."""
    return hashlib.sha256(str(repo_root).encode("utf-8")).hexdigest()[:12]


def _repo_root_for(ops_filepath: Path) -> Path | None:
    """Resolved repo toplevel containing ``ops_filepath``, or None if non-git."""
    from .store import _find_git_dir  # lazy: store imports this module

    git_dir = _find_git_dir(ops_filepath.resolve())
    if git_dir is None:
        return None
    return git_dir.parent.resolve()


def journal_path_for(
    ops_filepath: Path, state_dir: str | None = None
) -> Path | None:
    """Journal mirror path for an in-repo ``.ops`` file, or None if unresolvable.

    None when ``ops_filepath`` is not under a git repo (mirroring is then a
    no-op — there is no durable home to compute). ``state_dir`` is the config's
    ``paths.state_dir`` (:func:`journal_root`).
    """
    repo_root = _repo_root_for(ops_filepath)
    if repo_root is None:
        return None
    try:
        rel = ops_filepath.resolve().relative_to(repo_root)
    except ValueError:  # pragma: no cover - the ops file is always under its repo
        return None
    return journal_root(state_dir) / _repo_id(repo_root) / rel


def mirror_op(
    ops_filepath: Path, serialized: str, state_dir: str | None = None
) -> None:
    """Best-effort mirror-append ``serialized`` to the out-of-repo journal.

    ``serialized`` must be the exact bytes appended to the in-repo ``.ops`` file
    so the journal is byte-faithful and op-block-union recovery is lossless. Never
    raises: a journal failure degrades silently rather than failing the
    already-committed in-repo mutation. ``state_dir`` is the writing store's
    ``paths.state_dir``.
    """
    try:
        jpath = journal_path_for(ops_filepath, state_dir)
        if jpath is None:
            return
        jpath.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(jpath, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            os.write(fd, serialized.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
    except Exception:
        # Strictly best-effort: this side effect must NEVER fail the user's
        # mutation (the in-repo .ops write already succeeded). Catch broadly,
        # not just OSError — the default ``journal_root()`` calls ``Path.home()``
        # which raises ``RuntimeError`` (not OSError) when ``$HOME`` is unset and
        # there's no passwd entry (containers, minimal cron/CI), and
        # ``resolve()`` raises ``RuntimeError`` on a symlink loop. Letting either
        # escape would crash the very write the journal exists to protect.
        return


def _split_op_blocks(content: str) -> list[str]:
    """Split ``.ops`` content into op blocks, one per top-level ``- `` item.

    Each block is the exact bytes from one ``- `` line (start of a YAML list
    item) up to the next, preserving every line of the op intact.
    """
    blocks: list[str] = []
    current: list[str] = []
    for line in content.splitlines(keepends=True):
        if line.startswith("- ") and current:
            blocks.append("".join(current))
            current = [line]
        else:
            current.append(line)
    if current:
        blocks.append("".join(current))
    return blocks


def _union_op_blocks(target: str, backup: str) -> str:
    """Order-preserving union of ``.ops`` content at the OP-BLOCK granularity.

    Tracker ``.ops`` files are append-only logs of YAML list items (ops). This
    unions them at the op-block level — whole ops are deduped (identical ops,
    same ``clock``+``nonce``, serialize byte-identically) rather than individual
    lines. For the current format that is equivalent to a line-level union,
    because ``_serialize_op``'s per-op ``# <nonce>`` comment on every line makes
    every line unique to its op (so a line-dedup never collides); op-block is
    chosen as the one canonical primitive shared with the sync restorers, at the
    op granularity. The op compiler orders by Lamport clock, so appending
    backup-only blocks after the target's is safe.

    Precondition: dedup is by byte-exact block, which is sound because both the
    worktree ``.ops`` and the journal are written with the *same* ``serialized``
    bytes for a given op (store.py create/append sites and :func:`mirror_op`).
    Were a future path to re-serialize an op with even one differing byte, this
    would keep both copies — and the ``discuss`` fold appends unconditionally
    with no compile-time nonce backstop, so a byte-divergent duplicate discuss
    op would surface as a duplicated message. No current path re-serializes a
    worktree ``.ops`` after append, so this cannot arise today; a parsed
    ``(clock, nonce)`` key would harden it if that invariant ever weakens.
    """
    seen: set[str] = set()
    out: list[str] = []
    for content in (target, backup):
        for block in _split_op_blocks(content):
            if block not in seen:
                seen.add(block)
                out.append(block)
    return "".join(out)


def _locked_union_restore(worktree_file: Path, journal_content: str) -> bool:
    """Union ``journal_content`` into ``worktree_file`` under Store's per-file lock.

    Store appends to a worktree ``.ops`` file under ``fcntl.flock(fd, LOCK_EX)`` on
    that file's own fd (``store.py`` create / ``_append_op``). :func:`recover` does a
    whole-file read-modify-write, so without taking the SAME per-inode lock a
    concurrent append landing between recover's read and its rewrite is clobbered
    (INV-hakuv). This acquires that identical ``LOCK_EX`` around the read → union →
    rewrite, so recover serializes with appends: a concurrent append blocks until
    recover releases, then lands on top.

    The rewrite is IN PLACE — ``truncate`` + ``write`` on the held fd — never via
    ``os.replace``/rename, which would swap the inode out from under the lock and
    leave Store's flocked ``O_APPEND`` writing to a now-unlinked inode (worse than
    the original race). The fd is opened ``O_RDWR | O_CREAT`` (mode ``0o664`` with
    the umask cleared, matching Store's append site) so a worktree ``.ops`` the
    journal must recreate stays group-writable for two-user (agent + human) sharing.

    Returns ``True`` iff the file's content changed (an op was restored).
    """
    worktree_file.parent.mkdir(parents=True, exist_ok=True)
    old_umask = os.umask(0)
    try:
        fd = os.open(worktree_file, os.O_RDWR | os.O_CREAT, 0o664)
    finally:
        os.umask(old_umask)
    with os.fdopen(fd, "r+", encoding="utf-8") as f:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        try:
            current = f.read()
            merged = _union_op_blocks(current, journal_content)
            if merged == current:
                return False
            f.seek(0)
            f.truncate()
            f.write(merged)
            f.flush()
            os.fsync(f.fileno())
            return True
        finally:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _merged_ops(repo_root: Path, paths: list[str]) -> dict[str, str]:
    """What the sync target holds of ``paths``, those it does not have left out.

    The target is the remote-tracking branch of the config's ``sync`` section, or
    the local branch of that name when that one holds none of them. It is read as it
    was last fetched: an op merged since then counts as pending, and is restored.
    One ``git cat-file`` answers for all paths; it writes nothing and fires no
    hook. No answer means nothing is known to be merged.
    """
    from .sync import sync_target

    remote, branch = sync_target(repo_root)

    def ask(ref: str, names: list[str]) -> dict[str, str]:
        done = subprocess.run(  # nosec B603, B607
            ["git", "cat-file", "--batch"],  # noqa: S607
            input="".join(f"{ref}:{name}\n" for name in names).encode(),
            capture_output=True, cwd=repo_root, check=False,
        )
        found: dict[str, str] = {}
        at = 0
        for name in names:
            end = done.stdout.find(b"\n", at)
            if end < 0:
                break
            header, at = done.stdout[at:end].split(), end + 1
            if len(header) != 3:        # "<name> missing"
                continue
            size = int(header[2])
            if header[1] == b"blob":
                found[name] = done.stdout[at:at + size].decode("utf-8", "replace")
            at += size + 1
        return found

    return (ask(f"refs/remotes/{remote}/{branch}", paths)
            or ask(f"refs/heads/{branch}", paths))


def recover(repo_root: Path, root: Path | None = None) -> RecoverResult:
    """Union-restore journalled ops back into ``repo_root``'s worktree ``.ops``.

    A file whose every missing op the sync target already holds is left as it is
    (module docstring, "Only what is pending comes back").

    ``root`` is the journal root to read (default :func:`journal_root` for a
    config without ``paths.state_dir``). For each journal file under
    ``<root>/<repo_id>/``: op-block-union its
    content into the corresponding worktree ``.ops`` file, recreating the file if
    the worktree lost it entirely. The per-file rewrite takes Store's ``LOCK_EX``
    flock (:func:`_locked_union_restore`), so it serializes with concurrent Store
    appends instead of clobbering them (INV-hakuv). Idempotent — a worktree file
    that already contains every journalled op is left untouched (so a clean repo
    recovers to a no-op). recover only ever reads the journal and writes the
    worktree, never the reverse: the journal is the durable, append-only source.
    """
    repo_root = repo_root.resolve()
    jdir = (journal_root() if root is None else root) / _repo_id(repo_root)
    result = RecoverResult(journal_dir=jdir)
    if not jdir.is_dir():
        return result
    #: What the worktree lacks, per file: the journal's text and the missing ops.
    lacking: dict[str, tuple[str, set[str]]] = {}
    for dirpath, _dirs, files in os.walk(jdir):
        for fname in sorted(files):
            if not fname.endswith(".ops"):  # pragma: no cover - journal holds only .ops
                continue
            jfile = Path(dirpath) / fname
            rel = jfile.relative_to(jdir)
            # Explicit utf-8 (matching mirror_op's utf-8 write and the worktree
            # read in _locked_union_restore) — robust on non-utf-8 locales.
            journal_content = jfile.read_text(encoding="utf-8")
            if not journal_content:
                # A 0-byte journal file (mirror_op created it via O_CREAT but the
                # write failed) carries no op — skip it rather than materialize a
                # spurious empty worktree .ops.
                continue
            try:
                present = (repo_root / rel).read_text(encoding="utf-8")
            except FileNotFoundError:
                present = ""
            missing = set(_split_op_blocks(journal_content)) - set(_split_op_blocks(present))
            if missing:
                lacking[rel.as_posix()] = (journal_content, missing)
    merged = _merged_ops(repo_root, sorted(lacking)) if lacking else {}
    for name, (journal_content, missing) in lacking.items():
        if missing <= set(_split_op_blocks(merged.get(name, ""))):
            continue
        if _locked_union_restore(repo_root / name, journal_content):
            result.restored.append(name)
    return result


# ---------------------------------------------------------------------------
# Recovery suppression — is self-healing switched OFF, and does anyone own it?
# (WI-pohir, WI-gokuv)
# ---------------------------------------------------------------------------

#: The path ``do_sync`` and ``auto-pr`` hold while their own git operations run.
#: While it is HELD, the ``reference-transaction`` and ``post-checkout``
#: hooks (``git_hooks``) skip :func:`recover`, so that a concurrent
#: restore cannot put a journalled-but-uncommitted op back as an untracked file
#: and abort the very fast-forward that was about to commit it.
#:
#: IT IS A LOCK, NOT A FLAG, AND THAT IS THE POINT. A bare ``touch``ed file
#: cannot answer "does anyone still own this?", so a hard-killed holder would
#: leave self-healing off, indistinguishable from a legitimate 45-minute
#: ``auto-pr``. The OS releases an flock when the holding process exits, even on
#: SIGKILL, so the lock cannot leak across process lifetimes — the same design
#: as :class:`sync.SyncGate` (history: WI-nutin). The FILE existing means
#: nothing; only a live holder suppresses anything.
RECOVER_MARKER_NAME = "tracker-recover-disabled"

#: Body written by whoever takes the lock, so a peek can name the owner rather
#: than just report "busy". Mirrors ``SyncGate``'s ``pid`` / ``started`` body.
_OWNER_PID_RE: Final = re.compile(r"\bpid=(\d+)\b")


def _flock_is_held(path: Path) -> bool:
    """True iff some LIVE process holds an exclusive flock on ``path``.

    Deliberately NOT :func:`sync.check_sync_gate_held`, which deletes a stale
    lock file as a side effect — correct for that caller, wrong for a status
    probe. This one has no side effects at all: it opens, tries ``LOCK_SH``,
    and closes.

    A fresh ``open`` is what makes this usable from a hook that is itself a
    DESCENDANT of the holder and has inherited the holder's lock fd: the new
    open file description conflicts with the holder's exclusive lock, so an
    inherited fd does not blind the check. Verified, not assumed.
    """
    try:
        fh = open(path)
    except OSError:  # pragma: no cover - permission/FS error, or gone
        return False
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return False
    finally:
        fh.close()


def _pid_is_alive(pid: int) -> bool:
    """True iff ``pid`` names a live process. ``signal 0`` checks without
    delivering anything; ``EPERM`` means it exists and is not ours."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover - alive, different user
        return True
    return True


@dataclass(frozen=True)
class SuppressionStatus:
    """Whether ops self-healing is currently suppressed, and by whom.

    ``orphaned`` is the only field a caller should branch on, and it is a FACT
    rather than a wall-clock guess: the lock is held, and the process that
    recorded itself as its owner is gone. That can only be an inherited lock fd
    in a child the dead owner forked — see below — and it is the one state in
    which suppression outlives the thing it was protecting.
    """

    present: bool
    held: bool = False
    owner_pid: int | None = None
    owner_alive: bool = False
    orphaned: bool = False

    def warning(self) -> str | None:
        """Operator-facing text, or None when there is nothing to say.

        Nothing is said about a lock whose owner is alive (an auto-pr or a
        tracker sync doing its job), nor about a leftover FILE with no holder —
        the hooks do not consult the file's existence, so a stray file is
        inert. Only an orphaned lock is worth a reader's attention.
        """
        if not self.orphaned:
            return None
        return (
            f"[tracker] WARNING: ops self-healing is suppressed by an ORPHANED "
            f"lock.\n"
            f"  .git/{RECOVER_MARKER_NAME} is locked, but the process that took "
            f"it (pid {self.owner_pid}) is gone. A child it forked inherited the "
            f"lock fd and is still holding it — every git and curl subprocess "
            f"inherits it, and bash has no close-on-exec escape.\n"
            f"  While it is held, the reference-transaction and post-checkout "
            f"hooks skip their restore, so a `git reset --hard` or `git "
            f"checkout` drops pending .ops with nothing to restore them. The "
            f"journal still holds the data — degraded safety, not loss.\n"
            f"  It clears itself when that child exits, which is normally "
            f"seconds. If this persists, find the orphan holding the lock:\n"
            f"    lslocks | grep {RECOVER_MARKER_NAME}"
        )


def recover_suppression_status(git_dir: Path) -> SuppressionStatus:
    """Classify the recovery-suppression lock in ``git_dir``.

    No clock anywhere. A bare file cannot say whether anyone owns it, so it
    could only be judged by age against a grace period; a lock can, so the
    question "is somebody there" is answered rather than estimated, and marker
    age plays no part.
    """
    marker = git_dir / RECOVER_MARKER_NAME
    if not marker.exists():
        return SuppressionStatus(present=False)
    if not _flock_is_held(marker):
        # A leftover file with no holder. Inert: the hooks test the LOCK, not
        # the file.
        return SuppressionStatus(present=True)

    owner_pid: int | None = None
    try:
        match = _OWNER_PID_RE.search(marker.read_text())
        if match is not None:
            owner_pid = int(match.group(1))
    except OSError:  # pragma: no cover - vanished under us
        pass

    if owner_pid is None:
        # Held, but whoever took it recorded nothing. Treat as owned rather than
        # orphaned: claiming an orphan on missing evidence is the false-alarm
        # direction, and a holder that writes no body is a holder we do not know
        # how to indict.
        return SuppressionStatus(present=True, held=True)

    alive = _pid_is_alive(owner_pid)
    return SuppressionStatus(
        present=True, held=True, owner_pid=owner_pid, owner_alive=alive,
        orphaned=not alive,
    )


class RecoverSuppressionLock:
    """Hold the recovery-suppression lock for the span of a git operation.

    ``try_acquire`` returns False when someone else already holds it — e.g. an
    ``auto-pr`` that invoked this process — in which case this caller owns
    nothing and :meth:`release` does nothing. So an inner ``do_sync`` can never
    release an outer ``auto-pr``'s suppression; the lock expresses the nesting
    directly, with no separate ownership bookkeeping.
    """

    def __init__(self, git_dir: Path) -> None:
        self.path = git_dir / RECOVER_MARKER_NAME
        self._fh: TextIO | None = None

    def try_acquire(self) -> bool:
        try:
            fh = open(self.path, "a+")
        except OSError:  # pragma: no cover - unwritable .git
            return False
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.close()
            return False
        fh.seek(0)
        fh.truncate()
        fh.write(f"pid={os.getpid()} started={int(time.time())} holder=do_sync\n")
        fh.flush()
        self._fh = fh
        return True

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()
            self._fh = None
        try:
            self.path.unlink()
        except FileNotFoundError:  # pragma: no cover - race with another release
            pass
