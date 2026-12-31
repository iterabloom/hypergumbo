# SPDX-License-Identifier: MPL-2.0
"""Streamlined PR workflow for tracker-only changes.

Provides ``htrac sync`` — a purpose-built command that pushes tracker ops
files via a lightweight PR workflow: plumbing commit → push → poll CI →
merge → cleanup.  It is a much shorter path than the general-purpose
``auto-pr`` script, which is built for feature branches.

Also provides ``pending_sync_lines()`` for auto-sync: counts pending
uncommitted ops-file changes so the CLI can trigger sync after a
configurable threshold of accumulated changes.

Design:
- All git calls go through ``_git()`` for testability (single mock point).
  ``_git()`` accepts an optional ``env`` dict for plumbing calls that need
  custom environment variables (e.g. ``GIT_INDEX_FILE``).
- All forge API calls go through ``_api_call()`` using only stdlib
  ``urllib.request`` (no ``requests`` dependency). Two backends are
  supported and selected from the sync remote's host: ``github`` (the live
  one — ``api.github.com``, no ``/api/v1`` segment) and ``forgejo``
  (Gitea/Codeberg, ``/api/v1/repos``). The ``forgejo_*`` field names on
  ``PreflightResult`` are kept for backwards compatibility and carry the
  resolved backend's credentials either way.
- A GitHub remote's token is read from the variables the config's
  ``sync.github_token_env`` lists, in order (absent key: ``HG_GITHUB_TOKEN``
  alone; built-in defaults: ``HG_GITHUB_TOKEN``, ``GITHUB_TOKEN``,
  ``GH_TOKEN``); a Forgejo remote's from ``FORGEJO_TOKEN``. The two forges'
  tokens are not interchangeable. No program is started to find one:
  ``gh auth token`` is left to the user. The missing-token messages give
  the line to put in the repository's ``.env`` (read on every run, so it
  outlasts a reboot, which an ``export`` does not), and name ``gh auth
  token`` as a source of the value when ``GH_TOKEN`` is a name that is read.
  ``forge_backend()``, ``forge_token()``, ``api_base_from_url()`` and the
  missing-token messages are shared by preflight, the superseded-branch prune
  and ``htrac setup`` check 22, so all three resolve credentials the same way.
- A THIRD KIND OF REMOTE IS NO FORGE AT ALL: one that tests and merges what
  is pushed to it (backend ``push``, :data:`PUSH_BACKEND`). It has no pull
  requests and no API, and needs no token. A branch pushed there is judged by
  the remote, which on a pass moves its own base branch to the branch's tip
  and leaves what it found at ``refs/results/heads/<branch>``: a commit
  holding ``result.json`` (``state``, ``tip``, ``detail``) and the run's
  ``log.txt``. ``do_sync`` builds the same commit as for a forge, pushes it,
  and waits for a result ABOUT THAT COMMIT (:func:`_merge_by_push`): the
  result ref keeps the last word on a branch name, which after a rebuild is
  still about the commit before it. ``merged`` ends the sync; ``stale`` (the
  base moved) rebuilds the commit on the new base and pushes again, a bounded
  number of times, after removing this sync's own earlier commit from the
  branch (a removal that holds only while the branch is still that commit;
  never a forced push, which a shared repository refuses); every other word
  is a failure that says which. A remote is taken for one when its URL
  is not a forge's AND it shows the refs such a remote keeps
  (:func:`merges_what_is_pushed`); a remote that is neither is refused as
  before, since a branch pushed to a plain repository would wait for a word
  that never comes and stay there.
- The sync gate file (``.git/TRACKER_SYNC_PENDING``) provides mutual
  exclusion with ``auto-pr`` (which uses ``.git/PR_PENDING``).  The gate
  is held via ``fcntl.flock`` on an open file descriptor, which the OS
  releases unconditionally when the holding process exits — even on
  SIGKILL, segfault, or power loss — so a stale marker can never block
  subsequent operations.  See ``SyncGate`` and
  ``check_sync_gate_held`` below.
- The remote and the base branch come from the tracker config's ``sync``
  section (:func:`sync_target`; ``origin`` and ``dev`` when it is absent,
  ``origin`` and ``main`` in the built-in defaults). Below, ``origin/dev``
  stands for ``<sync.remote>/<sync.branch>``.
- Preflight checks fail fast on the first problem (sequential, short-circuit).
- ``do_sync()`` uses git plumbing (read-tree/write-tree/commit-tree) with a
  temporary index file to build the sync commit on top of ``origin/dev``
  *without* checking out a branch.  This is critical: the editable install
  means the Python interpreter uses whatever branch is checked out, so
  switching branches during a running bakeoff or test would break things.
  The plumbing approach builds the commit in a separate index, creates a
  branch ref with ``update-ref``, pushes, then cleans up — the working tree
  is never switched to another branch.  The one working-tree write: after a
  successful merge while on the base branch, the ops dirs are reset to HEAD
  (untracked ops files removed), local dev is fast-forwarded, and the
  pre-cleanup ops snapshot is union-restored.  try/finally ensures gate file and
  temp index cleanup.
- Data-loss safeguards and retry paths in ``do_sync()``: ops are staged
  additively (``git add --ignore-removal``, INV-lovih) so a stale working
  tree can never commit an op-log deletion; the destructive cleanup runs only
  when ``merge_succeeded`` is set (WI-lufal); ops are snapshotted before the
  cleanup and union-restored after it (``_snapshot_ops_files`` /
  ``_union_restore_ops``, INV-dalup); ``RecoverSuppressionLock`` is held for
  the whole sync.  On the Forgejo backend only, a stale-pending CI run (no
  jobs started) closes the PR, backs off and repushes, up to two retries.
  On both backends, if dev advanced during CI the sync commit is rebuilt on
  the new base and force-pushed.  On GitHub the PR is opened explicitly
  (``_create_pr``, ``POST /pulls``) and the head branch is deleted after
  merge (``_delete_remote_branch``).
- ``find_superseded_sync_branches()`` / ``prune_superseded_sync_branches()``
  garbage-collect ``tracker-sync/*`` branches whose merge into the base
  leaves its tree unchanged (exact tree equality via ``git merge-tree
  --write-tree``, git >= 2.38).  The predicate fails safe: anything
  undecidable yields an empty list.  Pruning closes the PR and deletes the
  remote branch best-effort, and defaults to ``dry_run``.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess  # nosec B404 — required for git subprocess calls
import time
from dataclasses import dataclass, field
from io import TextIOWrapper
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import yaml

from hypergumbo_tracker.journal import RecoverSuppressionLock, _union_op_blocks
from hypergumbo_tracker.models import (
    ABSENT_GITHUB_TOKEN_ENV,
    ConfigValidationError,
    TrackerConfig,
    load_config,
)
from hypergumbo_tracker.protected_config import ProtectedConfigError
from hypergumbo_tracker.sync_log import init_sync_log, write_log
from hypergumbo_tracker.validation import validate_all


# ---------------------------------------------------------------------------
# Sync gate (fcntl-based mutual exclusion)
# ---------------------------------------------------------------------------
#
# ``.git/TRACKER_SYNC_PENDING`` is an OS-managed lock file, not a marker
# whose mere existence means "sync in progress": a SIGKILL bypasses
# ``do_sync``'s ``finally`` block, so an existence-based marker could leak
# and block every subsequent operation until removed by hand (WI-nutin).
#
# A holder opens the file, calls ``fcntl.flock(LOCK_EX | LOCK_NB)``, and writes
# its PID + start-time + (later) PR number into the body for diagnostic
# messaging.  The OS releases the lock unconditionally on process exit,
# regardless of cause, so a stale lock file is automatically reusable —
# the next acquirer's ``LOCK_EX`` succeeds even if the file is non-empty.
#
# Non-destructive callers (preflight, auto-sync threshold check, the bash
# ``auto-pr`` script) use ``check_sync_gate_held`` (Python) or
# ``flock --shared --nonblock`` (bash) to peek at the lock state and
# auto-clean stale files.


def _format_gate_holder_message(content: str) -> str:
    """Format a friendly description of who is holding the sync gate.

    Parses ``pid=...``, ``started=...`` (Unix seconds), and ``pr=...``
    lines from the lock-file content.  Reports holder PID, alive/dead
    state (via ``kill(pid, 0)``), age of the lock, and the PR number it
    is working on if recorded.  Tone is reassuring: the message tells
    the reader the system has self-recovery and nothing manual is
    required.
    """
    holder_pid = ""
    started = ""
    pr_num = ""
    for line in content.splitlines():
        if line.startswith("pid="):
            holder_pid = line[4:].strip()
        elif line.startswith("started="):
            started = line[8:].strip()
        elif line.startswith("pr="):
            pr_num = line[3:].strip()

    age_str = ""
    if started.isdigit():
        age_secs = max(0, int(time.time()) - int(started))
        if age_secs < 60:
            age_str = f"{age_secs}s"
        elif age_secs < 3600:
            age_str = f"{age_secs // 60}m"
        else:
            hours, mins = divmod(age_secs // 60, 60)
            age_str = f"{hours}h{mins:02d}m"

    alive_state = ""
    if holder_pid.isdigit():
        try:
            os.kill(int(holder_pid), 0)
            alive_state = "alive"
        except ProcessLookupError:
            alive_state = "DEAD"
        except PermissionError:  # pragma: no cover — different-user lock
            alive_state = "alive (other user)"

    parts = ["tracker sync gate locked"]
    if holder_pid:
        suffix = f"by PID {holder_pid}"
        if alive_state:
            suffix += f" ({alive_state}"
            if age_str:
                suffix += f", started {age_str} ago"
            suffix += ")"
        parts.append(suffix)
    if pr_num:
        parts.append(f"working on PR #{pr_num}")
    msg = " ".join(parts) + "."
    if alive_state == "DEAD":
        msg += (
            " Stale lock — the OS will release it on the next acquire "
            "attempt; no manual cleanup needed."
        )
    else:
        msg += (
            " Your operation will be retried automatically when the "
            "sync completes."
        )
    return msg


class SyncGate:
    """fcntl-based exclusive lock for the tracker sync workflow.

    The OS releases the flock when the holding process exits — even on
    SIGKILL — so the gate cannot leak across process lifetimes.

    The lock file at ``self.lock_path`` is created on ``try_acquire``
    and removed on ``release``; its body records ``pid``, ``started``
    (Unix seconds), and optionally ``pr`` for diagnostic messages
    surfaced when other processes try to acquire the lock.

    Usage::

        gate = SyncGate(git_dir / "TRACKER_SYNC_PENDING")
        acquired, msg = gate.try_acquire()
        if not acquired:
            return SyncResult(success=False, error=msg, exit_code=1)
        try:
            ...                       # do work
            gate.update_pr(pr_num)    # record PR in lock body
            ...
        finally:
            gate.release()
    """

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fh: TextIOWrapper | None = None

    def try_acquire(self) -> tuple[bool, str]:
        """Acquire the gate non-blocking.

        Returns ``(True, "")`` on success — caller MUST call
        :meth:`release`.  Returns ``(False, friendly_message)`` if
        another process holds the lock, where ``friendly_message`` is
        produced by :func:`_format_gate_holder_message`.

        Stale lock files (file present but no holder, e.g. from a prior
        SIGKILL) are silently re-acquired by the OS — ``LOCK_EX`` simply
        succeeds, and we overwrite the body with our own state.
        """
        # Open r+ if exists, else create for write. ``a+`` works for
        # both: creates if missing, opens read/write, doesn't truncate.
        fh = open(self.lock_path, "a+")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.seek(0)
            content = fh.read()
            fh.close()
            return False, _format_gate_holder_message(content)
        self._fh = fh
        self._write_state(pr_num=None)
        return True, ""

    def update_pr(self, pr_num: int) -> None:
        """Record the PR number in the lock body for diagnostics."""
        if self._fh is None:  # pragma: no cover — defensive
            return
        self._write_state(pr_num=pr_num)

    def _write_state(self, pr_num: int | None) -> None:
        assert self._fh is not None
        self._fh.seek(0)
        self._fh.truncate()
        lines = [f"pid={os.getpid()}", f"started={int(time.time())}"]
        if pr_num is not None:
            lines.append(f"pr={pr_num}")
        self._fh.write("\n".join(lines) + "\n")
        self._fh.flush()

    def release(self) -> None:
        """Release the gate and remove the lock file.  Idempotent.

        The OS would release the flock on process exit anyway; calling
        this explicitly lets concurrent waiters proceed sooner and
        removes the lock file so the next ``try_acquire`` doesn't have
        to re-acquire over a stale body.
        """
        if self._fh is not None:
            try:
                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            finally:
                self._fh.close()
                self._fh = None
        try:
            self.lock_path.unlink()
        except FileNotFoundError:
            pass


def check_sync_gate_held(lock_path: Path) -> tuple[bool, str]:
    """Non-destructively check whether the sync gate is held.

    Returns ``(False, "")`` when the gate is free — including the case
    where a stale lock file exists but no live holder remains; the
    stale file is removed as a side effect.

    Returns ``(True, friendly_message)`` when an exclusive holder is
    present; ``friendly_message`` describes the holder.

    Used by :func:`preflight_check`, ``cli._maybe_auto_sync``'s
    pre-preflight gate, and the bash ``auto-pr`` script's gate checks
    so that callers see actionable diagnostics without having to take
    the lock themselves.
    """
    if not lock_path.exists():
        return False, ""
    try:
        fh = open(lock_path, "a+")
    except OSError:  # pragma: no cover — permission/FS error
        return False, ""
    try:
        try:
            # Shared lock: grants if no exclusive holder, blocks otherwise.
            fcntl.flock(fh.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.seek(0)
            content = fh.read()
            return True, _format_gate_holder_message(content)
        # No exclusive holder: stale file. Release shared lock, clean up.
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:  # pragma: no cover
            pass
        try:
            lock_path.unlink()
        except FileNotFoundError:  # pragma: no cover — race
            pass
        return False, ""
    finally:
        fh.close()


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------


@dataclass
class PreflightResult:
    """Result of pre-sync validation checks.

    Attributes:
        ok: True if all checks passed and sync can proceed.
        error: Human-readable error message if ok is False.
        repo_root: Resolved git repository root.
        git_dir: Path to .git directory.
        original_branch: Branch checked out when sync started.  Sync never
            switches branches; the post-merge working-tree cleanup in
            ``do_sync`` runs only when this is the base branch.
        changed_files: List of dirty tracker file paths (relative to repo root).
        api_base: Forge REST API base URL for this repo.
        forgejo_user: Effective forge username for the resolved ``backend`` —
            FORGEJO_USER on forgejo, the ``x-access-token`` PAT-auth placeholder
            on github (kept named ``forgejo_*`` for backwards compatibility).
        forgejo_token: Effective forge credential for the resolved ``backend`` —
            FORGEJO_TOKEN on forgejo, the first of the config's
            ``sync.github_token_env`` variables that is set on github (the two are NOT
            interchangeable: the Codeberg token would 401 against github.com).
        push_remote: Git remote to push to (the config's ``sync.remote``).
        backend: ``"forgejo"`` or ``"github"``, derived from the resolved
            ``api_base``; or ``"push"`` (:data:`PUSH_BACKEND`) for a remote
            that is no forge and merges what is pushed to it, where
            ``api_base`` and the credential fields are empty.
    """

    ok: bool
    error: str = ""
    repo_root: Path | None = None
    git_dir: Path | None = None
    original_branch: str = ""
    changed_files: list[str] = field(default_factory=list)
    api_base: str = ""
    forgejo_user: str = ""
    forgejo_token: str = ""
    push_remote: str = "origin"
    backend: str = "forgejo"


@dataclass
class SyncResult:
    """Result of the full sync workflow.

    Attributes:
        success: True if sync completed and the ops were merged.
        pr_number: Forge PR number (0 if not created, and always 0 through a
            remote that merges what is pushed to it: there is none).
        pr_url: Full URL to the merged PR.
        files_synced: Number of tracker files committed.
        error: Human-readable error if success is False.
        exit_code: Process exit code (0=success, 1=user error, 2=timeout,
            3=stale-pending / hung runner / a run that judged nothing).
        merged_sha: The commit the remote's base branch holds the ops in,
            when the remote merged a push (empty for a pull request).
    """

    success: bool
    pr_number: int = 0
    pr_url: str = ""
    files_synced: int = 0
    error: str = ""
    exit_code: int = 0
    merged_sha: str = ""

    def how(self) -> str:
        """How the ops were merged, for the line a command prints."""
        if self.pr_number:
            return f"PR #{self.pr_number}"
        return f"a push the remote merged as {self.merged_sha[:12]}"


# ---------------------------------------------------------------------------
# Pure / simple helpers
# ---------------------------------------------------------------------------


def _load_env(repo_root: Path) -> dict[str, str]:
    """Parse ``.env`` file into a dict.

    Handles ``KEY=VALUE`` lines, strips surrounding quotes from values,
    and ignores comments (lines starting with ``#``) and blank lines.
    Does NOT modify ``os.environ``.
    """
    env_path = repo_root / ".env"
    result: dict[str, str] = {}
    if not env_path.is_file():
        return result

    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        # Strip surrounding quotes (single or double)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        result[key] = value

    return result


def _api_base_for(host: str, owner: str, repo: str) -> str:
    """Build the REST API base for a forge host.

    GitHub uses a dedicated ``api.github.com`` host with no ``/api/v1``
    segment; Forgejo/Gitea (Codeberg, self-hosted) expose ``/api/v1/repos``
    under the forge host itself.
    """
    if host == "github.com":
        return f"https://api.github.com/repos/{owner}/{repo}"
    return f"https://{host}/api/v1/repos/{owner}/{repo}"


#: The variables a Forgejo remote's token is read from. A GitHub remote's are
#: the config's ``sync.github_token_env`` (:func:`github_token_names`). The two
#: backends' tokens are NOT interchangeable (the Codeberg token 401s against
#: github.com), so every reader picks by the remote's backend through
#: :func:`forge_token`: preflight, the superseded-branch prune, and
#: ``htrac setup`` check 22 (INV-zulin).
FORGEJO_TOKEN_VARS: tuple[str, ...] = ("FORGEJO_TOKEN",)

#: Where the value can come from for a user of the GitHub CLI. It names no
#: ``export``: a variable exported in a shell is gone after a reboot or in a
#: new terminal, so the messages send the token to ``.env`` instead.
_GH_CLI_HINT = "a GitHub CLI login prints its token with `gh auth token`"

#: Why the messages name ``.env`` and not ``export``.
_ENV_FILE_WHY = (
    "it is read on every run and outlasts a reboot, which an exported "
    "variable does not; list .env in .gitignore, and let only the accounts "
    "that sync read it"
)



def forge_backend(api_base: str) -> str:
    """``"github"`` for a github.com API base, else ``"forgejo"``."""
    return "github" if "api.github.com" in api_base else "forgejo"


def _token_vars(backend: str, github_names: tuple[str, ...]) -> tuple[str, ...]:
    """The variables ``backend``'s token is read from, in order."""
    return github_names if backend == "github" else FORGEJO_TOKEN_VARS


def forge_token(
    backend: str, env_vars: dict[str, str], github_names: tuple[str, ...],
) -> str:
    """The token sync presents to ``backend``, else ``""``.

    Variable by variable (``github_names`` for GitHub, the config's
    ``sync.github_token_env``; :data:`FORGEJO_TOKEN_VARS` for Forgejo), each
    from ``.env`` and then from the environment: a variable earlier in the
    list wins wherever it is set.
    """
    for name in _token_vars(backend, github_names):
        value = env_vars.get(name) or os.environ.get(name, "")
        if value:
            return value
    return ""


def _looked_for(backends: tuple[str, ...], github_names: tuple[str, ...]) -> str:
    """The variable names :func:`forge_token` reads for ``backends``, in order;
    then the line to put in ``.env`` for each backend (its first name), why a
    file, and the ``gh`` hint when ``GH_TOKEN`` is one of the names."""
    names = [n for b in backends for n in _token_vars(b, github_names)]
    lines = " or ".join(
        f"`{_token_vars(b, github_names)[0]}=<token>`" for b in backends
    )
    hint = f"; {_GH_CLI_HINT}" if "GH_TOKEN" in names else ""
    return (
        f"{', '.join(names)}). Put {lines} in the repository's .env "
        f"({_ENV_FILE_WHY}){hint}"
    )


def no_forge_token_message(github_names: tuple[str, ...]) -> str:
    """The error when no forge token is present (the forge may be unknown)."""
    return (
        "no forge token in .env or the environment (looked for "
        f"{_looked_for(('github', 'forgejo'), github_names)}"
    )


def missing_forge_token_message(
    backend: str, github_names: tuple[str, ...],
) -> str:
    """The error for a remote whose backend's token is absent."""
    return (
        f"no {backend} token in .env or the environment, required for the "
        f"{backend} remote (looked for {_looked_for((backend,), github_names)}"
    )


def _detect_api_base(repo_root: Path, remote: str = "origin") -> str:
    """Extract the REST API base URL from git remote ``remote``.

    Parses the remote URL (HTTPS or SSH) and returns the API endpoint —
    ``https://api.github.com/repos/{o}/{r}`` for a github.com origin, else the
    Forgejo/Gitea form ``https://{host}/api/v1/repos/{o}/{r}`` (e.g.
    ``https://codeberg.org/api/v1/repos/iterabloom/hypergumbo``).

    Returns empty string if the remote URL cannot be parsed.
    """
    result = _git(repo_root, "remote", "get-url", "--", remote, check=False)
    if result.returncode != 0:
        return ""
    return api_base_from_url(result.stdout.strip())


def api_base_from_url(url: str) -> str:
    """The REST API base for a remote URL (HTTPS or SSH), or ``""`` when the
    URL has neither shape. :func:`_detect_api_base` applied to a URL already
    in hand, for a caller that has read ``origin`` itself."""
    # HTTPS: https://host/owner/repo.git
    # Also handles embedded credentials: https://user:token@host/...
    m = re.match(
        r"https?://(?:[^@/]+@)?([^/]+)/([^/]+)/([^/]+?)(?:\.git)?$", url
    )
    if m:
        return _api_base_for(m.group(1), m.group(2), m.group(3))

    # SSH: git@host:owner/repo.git
    m = re.match(r"git@([^:]+):([^/]+)/([^/]+?)(?:\.git)?$", url)
    if m:
        return _api_base_for(m.group(1), m.group(2), m.group(3))

    return ""


#: The two environment variables a push's credential helper reads, and the
#: helper itself. git runs a ``!``-helper through ``sh -c``; the shell expands
#: the variables there, so no command line ever holds the token.
_CRED_USER_VAR = "HG_GIT_CRED_USER"
_CRED_TOKEN_VAR = "HG_GIT_CRED_TOKEN"  # nosec B105 - a variable NAME, not a value
_CREDENTIAL_HELPER = (
    f'!f() {{ echo "username=${_CRED_USER_VAR}"; '
    f'echo "password=${_CRED_TOKEN_VAR}"; }}; f'
)


def _git(
    repo_root: Path,
    *args: str,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a git command and return the result.

    Single mockable entry point for all git subprocess calls in this module.

    Args:
        repo_root: Working directory for the git command.
        *args: Git subcommand and arguments.
        check: If True, raise CalledProcessError on non-zero exit.
        env: Extra environment variables merged with os.environ.

    Returns:
        CompletedProcess with stdout/stderr captured as text.
    """
    run_env = None
    if env is not None:
        run_env = {**os.environ, **env}
    return subprocess.run(  # noqa: S603  # nosec B603, B607
        ["git", *args],  # noqa: S607
        capture_output=True,
        text=True,
        cwd=str(repo_root),
        check=check,
        env=run_env,
    )


def _api_call(
    method: str,
    url: str,
    token: str,
    data: dict[str, Any] | None = None,
    timeout: int = 15,
) -> tuple[int, dict[str, Any] | list[Any] | None]:
    """Make a forge (GitHub or Forgejo) API call via ``urllib.request``.

    Args:
        method: HTTP method (GET, POST, PATCH, etc.).
        url: Full API URL.
        token: Bearer token for authentication.
        data: JSON request body (optional).
        timeout: Request timeout in seconds.

    Returns:
        ``(http_status, parsed_json)`` on success.
        ``(0, None)`` on network/timeout error.
    """
    body = json.dumps(data).encode() if data else None
    req = Request(url, data=body, method=method)  # noqa: S310  # nosec B310
    req.add_header("Authorization", f"token {token}")
    req.add_header("Content-Type", "application/json")
    # GitHub's REST API wants an explicit Accept + pinned API version; Forgejo
    # uses plain JSON.  ``token <PAT>`` auth works on both forges.
    if "api.github.com" in url:
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
    else:
        req.add_header("Accept", "application/json")

    try:
        with urlopen(req, timeout=timeout) as resp:  # noqa: S310  # nosec B310
            status = resp.status
            resp_body = resp.read().decode()
            parsed = json.loads(resp_body) if resp_body else None
            return (status, parsed)
    except HTTPError as e:
        try:
            err_body = e.read().decode()
            parsed = json.loads(err_body) if err_body else None
        except Exception:
            parsed = None
        return (e.code, parsed)
    except (URLError, TimeoutError, OSError):
        return (0, None)


# ---------------------------------------------------------------------------
# API helpers
# ---------------------------------------------------------------------------


def _find_open_pr(
    api_base: str,
    token: str,
    branch: str,
    *,
    title: str = "",
) -> tuple[int, str] | None:
    """Find an open PR by head branch name or title.

    When pushing via Forgejo's AGit flow (``refs/for/``), the PR's
    ``head.ref`` is ``refs/pull/N/head`` rather than the branch name.
    To handle this, we also match by title when provided.

    Args:
        api_base: Forge API base URL for the repo.
        token: API bearer token.
        branch: Head branch name to search for.
        title: PR title to match as fallback (for AGit flow PRs).

    Returns:
        ``(pr_number, head_sha)`` if found, else ``None``.
    """
    status, body = _api_call(
        "GET",
        f"{api_base}/pulls?state=open&limit=50",
        token,
    )
    if status == 0 or body is None or not isinstance(body, list):
        return None

    for pr in body:
        head = pr.get("head", {})
        if head.get("ref") == branch or head.get("label") == branch:
            return (pr["number"], head.get("sha", ""))

    # Fallback: match by title (AGit flow sets refs/pull/N/head as ref)
    if title:
        for pr in body:
            if pr.get("title") == title:
                head = pr.get("head", {})
                return (pr["number"], head.get("sha", ""))

    return None


def _create_pr(
    api_base: str,
    token: str,
    *,
    head: str,
    base: str,
    title: str,
    body: str = "",
) -> tuple[int, str] | None:
    """Create a pull request via ``POST /pulls`` (the GitHub write path).

    Forgejo's AGit flow (``git push … refs/for/…``) opens the PR server-side,
    so the forgejo path never calls this — it discovers the PR with
    :func:`_find_open_pr`.  GitHub has no AGit equivalent: after a normal
    branch push the PR must be opened explicitly.

    ``POST /pulls`` returns ``201`` carrying the new PR's number and head SHA
    (the head SHA equals the commit just pushed, so no poll-for-PR is needed).
    On an idempotent retry the same head/base pair returns ``422`` ("A pull
    request already exists") — fall back to :func:`_find_open_pr`, which
    resolves because GitHub keys ``head.ref`` by the real branch name.  Any
    other status is a failure.

    Returns:
        ``(pr_number, head_sha)`` on success, else ``None``.
    """
    status, resp = _api_call(
        "POST",
        f"{api_base}/pulls",
        token,
        data={"title": title, "head": head, "base": base, "body": body},
    )
    if status == 201 and isinstance(resp, dict):
        head_obj = resp.get("head") or {}
        return (resp["number"], head_obj.get("sha", ""))
    if status == 422:
        return _find_open_pr(api_base, token, head, title=title)
    return None


def _elem_state(s: dict[str, Any]) -> str | None:
    """Return a commit-status element's state, tolerating both forge shapes.

    Forgejo commit-status elements key the per-element state under ``status``;
    GitHub combined-status elements key it under ``state``.  Returns the GitHub
    field when present, else the Forgejo field (else ``None``).

    Kept as a named helper so an ``or`` never sits beside a ``!=`` in a caller:
    ``s.get("state") or s.get("status") != "pending"`` would bind as
    ``s.get("state") or (s.get("status") != "pending")`` — a precedence trap
    that silently misreads a GitHub ``pending`` element as "started".
    """
    return s.get("state") or s.get("status")


def _poll_ci(
    api_base: str,
    token: str,
    head_sha: str,
    poll_interval: float = 10,
    timeout: float = 600,
    stale_pending_threshold: int = 90,
    backend: str = "forgejo",
) -> str:
    """Poll CI status until terminal state or timeout.

    Watches for the commit status context that signals tracker CI completion.
    Implements sole-holdout bypass: once 60s have passed since polling
    began, if all contexts but one have succeeded, treat it as success
    (the same "Scenario A" rule ``auto-pr`` applies).

    Stale-pending detection: if no job has left the pending state after
    ``stale_pending_threshold`` seconds, returns ``"stale_pending"`` so the
    caller can retry (close PR, repush).  Tracker CI completes in ~1 min,
    so 90s of all-pending is a strong signal of a hung runner or dispatch
    failure.

    Args:
        api_base: Forge API base URL.
        token: API bearer token.
        head_sha: Commit SHA to poll status for.
        poll_interval: Seconds between polls.
        timeout: Maximum seconds to wait.
        stale_pending_threshold: Seconds before declaring stale-pending.
        backend: Forge backend, ``"forgejo"`` or ``"github"``.  On
            ``"github"`` a single Woodpecker commit-status stays ``pending``
            for the whole build, so stale-pending detection is disabled (a
            non-empty ``statuses`` list counts as "started"); a genuinely
            stuck build is still caught by ``timeout``.

    Returns:
        ``"success"``, ``"failure"``, ``"timeout"``, or
        ``"stale_pending"``.
    """
    deadline = time.monotonic() + timeout
    start = time.monotonic()
    any_job_started = False

    while time.monotonic() < deadline:
        status_code, body = _api_call(
            "GET",
            f"{api_base}/commits/{head_sha}/status",
            token,
        )
        if status_code == 0 or body is None or not isinstance(body, dict):
            time.sleep(poll_interval)
            continue

        state = body.get("state", "pending")
        statuses = body.get("statuses") or []

        # Don't trust aggregate state when no statuses exist yet —
        # CI hasn't started.  Wait for at least one status to appear.
        if not statuses:
            time.sleep(poll_interval)
            continue

        if state == "success":
            return "success"
        if state == "failure" or state == "error":
            return "failure"

        # Track whether any job has left pending state.  On the GitHub backend
        # Woodpecker posts a single commit-status that stays "pending" for the
        # entire build, so "no element has left pending" is normal rather than
        # a hung runner — treat a non-empty statuses list as "started" and let
        # the overall timeout catch a genuinely stuck build.  (Forgejo Actions
        # emits multiple jobs that flip quickly, so the heuristic holds there.)
        if not any_job_started:
            if backend == "github" or any(
                _elem_state(s) != "pending" for s in statuses
            ):
                any_job_started = True
            elif time.monotonic() - start >= stale_pending_threshold:
                _log(
                    f"stale-pending: no CI jobs started after "
                    f"{stale_pending_threshold}s — possible hung runner"
                )
                return "stale_pending"

        # Sole-holdout bypass: if all but one context succeeded and we've
        # been waiting long enough, treat as success
        if len(statuses) > 1:
            non_success = [
                s for s in statuses if _elem_state(s) != "success"
            ]
            if len(non_success) == 1 and time.monotonic() > deadline - (timeout - 60):
                return "success"

        time.sleep(poll_interval)

    return "timeout"


def _log(msg: str) -> None:
    """Write a sync diagnostic message to stderr and the sync log file."""
    write_log(msg)


def _close_pr(api_base: str, token: str, pr_num: int) -> bool:
    """Close a PR without merging (used to cancel hung CI runs)."""
    status, _ = _api_call(
        "PATCH",
        f"{api_base}/pulls/{pr_num}",
        token,
        data={"state": "closed"},
    )
    return status == 200


def _delete_remote_branch(api_base: str, token: str, branch: str) -> bool:
    """Delete a remote branch via GitHub's git-refs API (best-effort).

    GitHub's normal-branch PR flow leaves the head branch on the server after
    merge; the AGit flow never created one.  Deleting it keeps the scoped
    Lamport branch set small (parity with AGit).  ``DELETE
    /git/refs/heads/{branch}`` returns ``204``; an already-gone branch returns
    ``422``.  Non-fatal — the caller ignores the result.
    """
    status, _ = _api_call(
        "DELETE",
        f"{api_base}/git/refs/heads/{branch}",
        token,
    )
    return status == 204


def _check_pr_merged(
    api_base: str, token: str, pr_num: int
) -> bool:
    """Check whether a PR is merged by fetching its current state."""
    check_status, check_body = _api_call(
        "GET",
        f"{api_base}/pulls/{pr_num}",
        token,
    )
    return (
        check_status == 200
        and isinstance(check_body, dict)
        and bool(check_body.get("merged"))
    )


def _merge_pr(
    api_base: str,
    token: str,
    pr_num: int,
    backend: str = "forgejo",
) -> bool:
    """Merge a PR, cascading through merge strategies.

    Forgejo (AGit) path: ``POST /pulls/{n}/merge`` with ``{"Do": …}``,
    cascading fast-forward-only → rebase → merge-commit.  A ``204`` (or a
    ``200`` verified via GET) means merged.  AGit-flow PRs lack a real branch,
    so Forgejo's fast-forward silently no-ops (``200`` with ``merged: false``)
    — hence the follow-up GET verification.

    GitHub path: ``PUT /pulls/{n}/merge`` with ``{"merge_method": …}``,
    cascading rebase → merge-commit.  Rebase reproduces the ff-first linear
    intent (the sync commit is built on ``origin/dev``'s tip, so it is normally
    already a fast-forward); success is a ``200`` carrying ``{"merged": true}``.

    After each attempt, verifies the PR is actually merged before declaring
    success.  ``405``/``409`` (blocked/conflict) may just mean already-merged
    (idempotent) — checked before falling through.

    Args:
        api_base: Forge REST API base URL.
        token: API bearer token.
        pr_num: Pull request number.
        backend: Forge backend, ``"forgejo"`` or ``"github"``.

    Returns:
        True if merge succeeded or PR was already merged.
    """
    merge_url = f"{api_base}/pulls/{pr_num}/merge"

    if backend == "github":
        method = "PUT"
        data_key = "merge_method"
        strategies = [("rebase", "rebase"), ("merge", "merge commit")]
    else:
        method = "POST"
        data_key = "Do"
        strategies = [
            ("fast-forward-only", "fast-forward"),
            ("rebase", "rebase"),
            ("merge", "merge commit"),
        ]

    for do_value, label in strategies:
        status, body = _api_call(
            method, merge_url, token, data={data_key: do_value},
        )

        if status == 204:
            _log(f"merged via {label}")
            return True

        if status == 200:
            # GitHub returns 200 with ``{"merged": true}`` on success.  Forgejo
            # sometimes returns 200 with the PR object WITHOUT merging (AGit
            # fast-forward-only), so a 200 lacking an explicit ``merged: true``
            # is verified with a follow-up GET before it is trusted.
            if isinstance(body, dict) and body.get("merged"):
                _log(f"merged via {label}")
                return True
            if _check_pr_merged(api_base, token, pr_num):
                _log(f"merged via {label}")
                return True
            _log(f"{label} returned 200 but PR not merged, "
                 f"trying next strategy")
            continue

        # 405/409 = merge blocked or conflict
        if status in (405, 409):
            # Could be already merged (idempotent) or genuinely blocked
            if _check_pr_merged(api_base, token, pr_num):
                _log("PR already merged")
                return True
            msg = ""
            if isinstance(body, dict):
                msg = body.get("message", "")
            _log(f"{label} blocked (HTTP {status}): {msg}")
            continue

        _log(f"{label} failed (HTTP {status})")
        continue

    return False


# ---------------------------------------------------------------------------
# Core functions
# ---------------------------------------------------------------------------


_TRACKER_PATHS = (
    ".agent/tracker/.ops/",
    ".agent/tracker-workspace/.ops/",
)

_TRACKER_PATH_RE = re.compile(
    r"^\.agent/tracker(-workspace)?/\.ops/"
)

_OPS_PATHS = (
    ".agent/tracker/.ops/",
    ".agent/tracker-workspace/.ops/",
)

AUTO_SYNC_DEFAULT_THRESHOLD = 80


def _snapshot_ops_files(repo_root: Path) -> dict[Path, str]:
    """Capture the on-disk content of every tracker ops file under *repo_root*.

    Taken immediately before the destructive post-sync cleanup so any mutation
    written in the ``git add`` → cleanup race window can be union-restored
    afterward (INV-dalup).  Only existing files are captured; missing ops
    directories are skipped.
    """
    snapshot: dict[Path, str] = {}
    for ops_rel in _OPS_PATHS:
        ops_dir = repo_root / ops_rel
        if not ops_dir.is_dir():
            continue
        for entry in ops_dir.iterdir():
            if entry.is_file():
                snapshot[entry] = entry.read_text()
    return snapshot


def _union_restore_ops(snapshot: dict[Path, str]) -> None:
    """Re-apply snapshotted ops content the post-sync cleanup discarded.

    For each captured file: if it still exists (reset to the sync-commit state
    by ``checkout HEAD`` and the ff-only merge), op-block-union-append any
    snapshot ops the merge lacks; if it was unlinked (a new item absent from the
    sync commit), recreate it from the snapshot.  Idempotent for files not
    mutated post-snapshot — the union returns the current content unchanged, so
    no spurious rewrite occurs (INV-dalup).

    Uses the op-BLOCK union (:func:`journal._union_op_blocks`), the single
    canonical restore primitive shared with the journal. It dedups whole ops
    (the semantic unit of an append-only ``.ops`` log) rather than individual
    lines. For the current format that gives the same result as a line-level
    union: ``_serialize_op`` stamps a per-op ``# <nonce>`` comment on every
    non-empty line (width set to ``sys.maxsize`` so no scalar folds), so no
    line is shared across ops. Op-block granularity is used so that one
    primitive serves both the journal restore and this sync restore.
    """
    for path, backup_content in snapshot.items():
        if path.exists():
            current = path.read_text()
            merged = _union_op_blocks(current, backup_content)
            if merged != current:
                path.write_text(merged)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(backup_content)


def _stage_tracker_ops_additive(
    repo_root: Path, idx_env: dict[str, str]
) -> str:
    """Stage tracker ops into the sync's temp index ADDITIVELY — never a removal.

    Returns ``""``, or git's words when the staging failed.

    The sync seeds its index from ``origin/dev``'s tree (which holds every
    item's append-only op-log), then stages the working-tree ops on top.  A
    plain ``git add -- <ops dirs>`` reconciles the index to the working tree,
    which means it stages a *deletion* for any op-log file present in the
    seeded base tree but absent from the working tree.  A stale/incomplete
    working tree (local dev behind origin, or files dropped by an intervening
    ``git checkout``) would then silently become a sync commit that DELETES
    items from the corpus (INV-lovih).

    ``--ignore-removal`` (a.k.a. ``--no-all``) stages additions and
    modifications only, never removals — so the sync can never delete an op-log
    it merely failed to see.  Op-logs are append-only union-merge CRDT logs and
    a sync is always additive toward them (even a tombstoned item keeps its
    file, with a delete *op* appended), so suppressing removals is purely
    loss-preventing and never drops legitimate content.

    The return value is for a caller that must not take an index with no op
    in it for a sync that has nothing to add: ``git add`` refuses the whole
    command when one of its paths matches nothing (a repository with one of
    the two ops directories and not the other), and stages neither.
    """
    added = _git(
        repo_root, "add", "--ignore-removal", "--", *_TRACKER_PATHS,
        check=False, env=idx_env,
    )
    return "" if added.returncode == 0 else (added.stderr.strip() or "git add failed")


def _sum_added_lines(numstat_output: str) -> int:
    """Parse ``git diff --numstat`` output and sum the 'added' column.

    Each line has the format ``<added>\\t<deleted>\\t<path>``.
    Binary files show ``-`` instead of numbers; they are skipped.
    Malformed lines are silently ignored.

    Returns:
        Total number of added lines across all entries.
    """
    total = 0
    for line in numstat_output.splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 2:
            continue
        added = parts[0]
        if added == "-":
            continue
        try:
            total += int(added)
        except ValueError:
            continue
    return total


# Match the short, human-recognizable head of a tracker item ID — the kind
# prefix plus the first mnemonic segment, e.g. ``WI-jafat`` out of the full
# ``WI-jafat-jujih-rulon-...`` slug.  Non-item ops-dir files (``.edit-mode``,
# ``.gitattributes``) start lower-case and never match.
_ITEM_ID_RE = re.compile(r"\.([A-Z]+-[a-z0-9]+)")


def _short_item_ids(changed_files: list[str]) -> list[str]:
    """Derive short tracker item IDs from a list of changed ops file paths.

    Each tracker ops file is named ``.<ID>.ops`` where ``<ID>`` is the full
    eight-segment slug (e.g. ``WI-jafat-jujih-...``).  This returns the short
    head of each ID (``WI-jafat``) — recognizable in a PR title without being
    unwieldy — in first-seen order, de-duplicated.  Files that are not item
    ops (``.edit-mode``, ``.gitattributes``) are skipped.

    Args:
        changed_files: Repo-relative paths of dirty tracker ops files.

    Returns:
        Ordered, de-duplicated list of short item IDs.
    """
    ids: list[str] = []
    seen: set[str] = set()
    for path in changed_files:
        match = _ITEM_ID_RE.search(os.path.basename(path))
        if not match:
            continue
        short = match.group(1)
        if short not in seen:
            seen.add(short)
            ids.append(short)
    return ids


def _format_sync_title(
    file_count: int,
    op_count: int,
    item_ids: list[str],
    max_ids: int = 3,
) -> str:
    """Build a rich, varied PR title for a tracker auto-sync.

    A tracker sync runs frequently and unattended, so its PR title should be
    both informative and distinct from the previous sync's.  Titles that
    differ only by a small integer (e.g. ``tracker: sync N file(s)``) trip a
    forge-side title-similarity check that flags them as duplicate
    submissions, rejecting the PR and opening the auto-sync circuit breaker.
    Naming the op count and the most-touched item IDs makes each title
    genuinely distinct and useful when browsing the PR list.

    Args:
        file_count: Number of ops files in this sync.
        op_count: Number of op-lines (added lines) in this sync.
        item_ids: Short item IDs (see :func:`_short_item_ids`), most-touched
            first.
        max_ids: Maximum number of IDs to name before summarizing the rest.

    Returns:
        A title such as
        ``tracker: 6 files (142 ops) — INV-luhur, INV-virik, INV-numat``.
    """
    files_word = "file" if file_count == 1 else "files"
    head = f"tracker: {file_count} {files_word} ({op_count} ops)"
    if not item_ids:
        return head
    shown = item_ids[:max_ids]
    suffix = ", ".join(shown)
    remaining = len(item_ids) - len(shown)
    if remaining > 0:
        suffix += f" +{remaining} more"
    return f"{head} — {suffix}"


def sync_target(repo_root: Path) -> tuple[str, str]:
    """The ``(remote, branch)`` the tracker config's ``sync`` section names.

    Read from ``repo_root/.agent/tracker`` (where sync's validation reads the
    tracker too). A config that cannot be loaded counts as one without the
    section, ``origin`` and ``dev``: the counters here must not raise, and the
    sync itself refuses such a config at its validation step.
    """
    config = _repo_config(repo_root)
    if config is None:
        return "origin", "dev"
    return config.sync_remote, config.sync_branch


def github_token_names(repo_root: Path) -> tuple[str, ...]:
    """The variables a GitHub token is read from: the config's
    ``sync.github_token_env``, read as :func:`sync_target` reads its keys (an
    unloadable config counts as one without the key: ``HG_GITHUB_TOKEN``)."""
    config = _repo_config(repo_root)
    if config is None:
        return ABSENT_GITHUB_TOKEN_ENV
    return config.sync_github_token_env


def _repo_config(repo_root: Path) -> TrackerConfig | None:
    """The tracker config of ``repo_root/.agent/tracker``, None when it
    cannot be loaded (the callers take the absent-key values then)."""
    try:
        return load_config(repo_root / ".agent" / "tracker")
    except (
        ConfigValidationError, ProtectedConfigError, yaml.YAMLError, OSError,
        ValueError, TypeError, AttributeError,
    ):
        return None


#: What the tracker calls ``.git/PR_PENDING`` in its messages. Any tool may
#: write the file while a pull request of its own is in flight; hypergumbo's
#: ``auto-pr`` script is the writer the tracker was built beside.
PR_GATE_DESCRIPTION = (
    ".git/PR_PENDING, the pull-request gate file (hypergumbo's auto-pr "
    "writes it while its pull request is in flight)"
)


def remote_configured(repo_root: Path, remote: str) -> bool:
    """Whether git knows ``remote`` in ``repo_root``."""
    return _git(
        repo_root, "remote", "get-url", "--", remote, check=False,
    ).returncode == 0


def pending_sync_lines(
    repo_root: Path, remote: str | None = None, branch: str | None = None,
) -> int:
    """Count pending tracker ops lines (not yet synced to origin/dev).

    ``remote`` and ``branch`` default to :func:`sync_target`'s.

    Diffs working tree ops against ``origin/dev`` (the sync target) rather
    than ``HEAD``.  The plumbing approach leaves synced ops dirty relative to
    the local branch HEAD, so diffing against HEAD would re-count ops a
    previous ``do_sync()`` already merged to ``origin/dev`` and trigger
    duplicate sync PRs.

    Falls back to ``HEAD`` when ``origin/dev`` doesn't exist (fresh clone,
    disconnected state, or non-standard remote setup).

    Also counts untracked ops files (new files not yet in any commit).

    Returns 0 if git fails or no changes exist.
    """
    total = 0

    # 0. Determine diff base: the sync target is the only authoritative
    #    remote branch (WI-hajif).
    if remote is None or branch is None:
        configured_remote, configured_branch = sync_target(repo_root)
        remote = configured_remote if remote is None else remote
        branch = configured_branch if branch is None else branch
    diff_base = "HEAD"
    remote_ref = f"{remote}/{branch}"
    rev_result = _git(
        repo_root, "rev-parse", "--verify", remote_ref, check=False,
    )
    if rev_result.returncode == 0 and rev_result.stdout.strip():
        diff_base = remote_ref

    # 1. Tracked changes (staged + unstaged) relative to diff base
    numstat_args = ["diff", diff_base, "--numstat", "--"]
    numstat_args.extend(_OPS_PATHS)
    result = _git(repo_root, *numstat_args, check=False)
    if result.returncode == 0 and result.stdout.strip():
        total += _sum_added_lines(result.stdout)

    # 2. Untracked files in ops directories
    untracked_args = ["ls-files", "--others", "--exclude-standard", "--"]
    untracked_args.extend(_OPS_PATHS)
    result = _git(repo_root, *untracked_args, check=False)
    if result.returncode == 0 and result.stdout.strip():
        for fpath in result.stdout.strip().splitlines():
            full = repo_root / fpath
            if full.is_file():
                try:
                    total += len(full.read_text().splitlines())
                except OSError:
                    pass

    return total


#: The backend of a remote that is no forge: it tests what is pushed to it and
#: merges it itself.
PUSH_BACKEND = "push"

#: The refs such a remote keeps: its results, and its notes on what it merged.
_PUSH_REMOTE_REFS = ("refs/results/*", "refs/notes/ci")

#: Where a fetched result is kept in this repository while a sync waits.
_RESULT_REF = "refs/tracker-sync-result/current"

#: How many times a sync rebuilds its commit because the remote's base moved.
PUSH_MAX_REBUILDS = 5

_STALE_STATES = ("stale", "stale-after-run")
_NOT_JUDGED_STATES = ("machine-failure", "error")


def merges_what_is_pushed(repo_root: Path, remote: str) -> bool:
    """Whether ``remote`` is one that tests and merges what is pushed to it.

    Two things together: its URL is not a forge's (:func:`api_base_from_url`
    finds no API in it), and the remote, asked, shows a ref such a remote
    keeps. The second is what tells it from a plain repository at a path or
    behind an SSH alias, to which a sync branch must not be pushed: nothing
    there would ever judge it. A remote that does not answer is not one.
    """
    return not _detect_api_base(repo_root, remote) and shows_push_refs(
        repo_root, remote,
    )


def shows_push_refs(repo_root: Path, remote: str) -> bool:
    """The second half of :func:`merges_what_is_pushed`, for a caller that
    has read the remote's URL itself and found no forge in it."""
    listed = _git(
        repo_root, "ls-remote", "--", remote, *_PUSH_REMOTE_REFS, check=False,
    )
    return listed.returncode == 0 and bool(listed.stdout.strip())


def _not_a_forge_message(remote: str) -> str:
    return (
        f"could not parse a forge API URL from remote '{remote}', and the "
        "remote shows no sign of testing and merging what is pushed to it "
        f"(none of: {', '.join(_PUSH_REMOTE_REFS)})"
    )


def _build_sync_commit(
    repo_root: Path, idx_env: dict[str, str], base_sha: str, message: str,
) -> tuple[str, str]:
    """A commit on ``base_sha`` holding its tree plus the working tree's ops.

    Returns ``(commit, "")``, or ``("", why)``. The commit is ``base_sha``
    itself when the ops add nothing to its tree: there is then nothing to
    push. Staging is additive, as everywhere in a sync (INV-lovih).
    """
    read = _git(repo_root, "read-tree", base_sha, check=False, env=idx_env)
    if read.returncode != 0:
        return "", f"read-tree failed: {read.stderr.strip()}"
    not_staged = _stage_tracker_ops_additive(repo_root, idx_env)
    if not_staged:
        return "", f"the ops could not be staged: {not_staged}"
    tree = _git(repo_root, "write-tree", check=False, env=idx_env)
    if tree.returncode != 0:
        return "", f"write-tree failed: {tree.stderr.strip()}"
    base_tree = _git(repo_root, "rev-parse", f"{base_sha}^{{tree}}", check=False)
    if base_tree.stdout.strip() == tree.stdout.strip():
        return base_sha, ""
    commit = _git(
        repo_root, "-c", "commit.gpgSign=false",
        "commit-tree", tree.stdout.strip(), "-p", base_sha, "-m", message,
        check=False,
    )
    if commit.returncode != 0:
        return "", f"commit-tree failed: {commit.stderr.strip()}"
    return commit.stdout.strip(), ""


def _read_result(repo_root: Path, remote: str, branch: str) -> dict[str, Any] | None:
    """The remote's result for ``branch``, or None when there is none or it
    could not be fetched or read just now (the caller looks again)."""
    fetched = _git(
        repo_root, "fetch", "--quiet", "--", remote,
        f"+refs/results/heads/{branch}:{_RESULT_REF}", check=False,
    )
    if fetched.returncode != 0:
        return None
    shown = _git(repo_root, "show", f"{_RESULT_REF}:result.json", check=False)
    if shown.returncode != 0:
        return None
    try:
        result = json.loads(shown.stdout)
    except ValueError:
        return None
    return result if isinstance(result, dict) else None


def _merge_by_push(
    repo_root: Path,
    preflight: PreflightResult,
    branch: str,
    base_branch: str,
    commit_sha: str,
    idx_env: dict[str, str],
    message: str,
    poll_interval: float,
    timeout: float,
) -> SyncResult:
    """Push the sync commit to a remote that merges what is pushed to it, and
    wait for its word. See the module docstring for the protocol.

    One deadline covers every round. A result is acted on only when it names
    the commit pushed; one that could not be read is looked for again.
    """
    remote = preflight.push_remote
    ref = f"refs/heads/{branch}"
    base_ref = f"{remote}/{base_branch}"
    deadline = time.monotonic() + timeout
    tip = commit_sha
    at_remote = ""          # this sync's commit the remote's branch is at
    rebuilds = 0
    try:
        while True:
            if at_remote:
                # The rebuilt commit takes the place of this sync's earlier
                # one. Not by a forced push: a shared repository refuses every
                # non-fast-forward push to a branch, leased or not
                # (``receive.denyNonFastForwards``, which ``git init
                # --shared`` sets). The earlier commit is removed, which holds
                # only while the branch is still that commit, and the new one
                # is then an ordinary push of a new branch.
                removed = _git(
                    repo_root, "push", "--quiet",
                    f"--force-with-lease={ref}:{at_remote}", "--", remote,
                    f":{ref}", check=False,
                )
                if removed.returncode != 0:
                    return SyncResult(
                        success=False, exit_code=1,
                        error=(
                            f"the branch {branch} at {remote} could not be "
                            "replaced with the rebuilt sync commit: "
                            f"{removed.stderr.strip() or 'no reason given'}"
                        ),
                    )
            pushed = False
            refusal = ""
            for attempt in range(1, 4):
                push = _git(
                    repo_root, "push", "--quiet", "--", remote,
                    f"{tip}:{ref}", check=False,
                )
                if push.returncode == 0:
                    pushed = True
                    break
                refusal = push.stderr.strip()
                if attempt < 3:
                    time.sleep(5)
            if not pushed:
                # The remote's own words: such a remote refuses a push for
                # reasons of its own, and says which.
                return SyncResult(
                    success=False, exit_code=1,
                    error=f"push failed after 3 attempts: {refusal or 'no reason given'}",
                )
            at_remote = tip

            state, detail = "", ""
            while True:
                result = _read_result(repo_root, remote, branch)
                if result is not None and result.get("tip") == tip:
                    state = str(result.get("state") or "")
                    detail = str(result.get("detail") or "")
                    break
                if time.monotonic() >= deadline:
                    return SyncResult(
                        success=False,
                        error=(
                            f"no result from {remote} in {timeout:g}s; the "
                            f"branch {branch} stays queued there, and its ops "
                            "merge when it is judged"
                        ),
                        exit_code=2,
                    )
                time.sleep(poll_interval)

            if state in ("merged", "already-merged"):
                # The branch has done its work. Removed only while it is still
                # this commit; a failure here is litter, not a failed sync.
                _git(
                    repo_root, "push", "--quiet",
                    f"--force-with-lease={ref}:{tip}", "--", remote, f":{ref}",
                    check=False,
                )
                return SyncResult(success=True, merged_sha=tip, exit_code=0)
            if state in _STALE_STATES:
                rebuilds += 1
                if rebuilds > PUSH_MAX_REBUILDS:
                    return SyncResult(
                        success=False,
                        error=(
                            f"{remote}'s {base_branch} moved under the sync "
                            f"{rebuilds} times in a row; not merged"
                        ),
                        exit_code=1,
                    )
                _git(repo_root, "fetch", "--", remote, base_branch, check=False)
                new_base = _git(repo_root, "rev-parse", base_ref, check=False)
                if new_base.returncode != 0:  # pragma: no cover - the ref was just read
                    return SyncResult(
                        success=False, exit_code=1,
                        error=f"cannot resolve {base_ref}: {new_base.stderr.strip()}",
                    )
                base_sha = new_base.stdout.strip()
                tip, why = _build_sync_commit(repo_root, idx_env, base_sha, message)
                if not tip:
                    return SyncResult(success=False, error=why, exit_code=1)
                _log(f"{remote}'s {base_branch} moved; sync commit rebuilt on {base_sha[:8]}")
                if tip == base_sha:
                    # The move brought these very ops: nothing is left to merge.
                    _git(
                        repo_root, "push", "--quiet",
                        f"--force-with-lease={ref}:{at_remote}", "--", remote,
                        f":{ref}", check=False,
                    )
                    return SyncResult(success=True, merged_sha=base_sha, exit_code=0)
                _git(repo_root, "update-ref", ref, tip, check=False)
                continue
            if state == "red":
                return SyncResult(
                    success=False, exit_code=1,
                    error=(
                        f"the run at {remote} failed: {detail or 'no reason given'}. "
                        f"Its log: git fetch {remote} refs/results/heads/{branch} "
                        "&& git show FETCH_HEAD:log.txt"
                    ),
                )
            if state == "awaiting-approval":
                return SyncResult(
                    success=False, exit_code=1,
                    error=(
                        f"{remote} holds the sync for its owner's approval "
                        f"({detail or 'no reason given'}); sync does not wait "
                        "for one. Approved, it merges there by itself"
                    ),
                )
            if state in _NOT_JUDGED_STATES:
                return SyncResult(
                    success=False, exit_code=3,
                    error=(
                        f"{remote} could not judge the sync ({state}: "
                        f"{detail or 'no reason given'}): not a failure of the "
                        "ops. Run sync again"
                    ),
                )
            return SyncResult(
                success=False, exit_code=1,
                error=f"{remote} did not merge it: {state}: {detail or 'no reason given'}",
            )
    finally:
        _git(repo_root, "update-ref", "-d", _RESULT_REF, check=False)


def preflight_check(
    repo_root: Path, remote: str | None = None,
) -> PreflightResult:
    """Run sequential pre-sync checks, fail-fast on first problem.

    ``remote`` defaults to :func:`sync_target`'s.

    Checks (in order):
    1. Git repo: verify .git directory exists.
    2. Gate files: abort while a pull request (``.git/PR_PENDING``) or a
       sync is in flight.
    3. Current branch: recorded so ``do_sync`` knows whether it is on the
       base branch (sync itself never switches branches).
    4. No staged non-tracker files: abort if non-tracker files are staged.
    5. Dirty tracker files: check for changes to commit.
    6. Credentials: at least one forge token (.env or environment), unless
       the remote is one that merges what is pushed to it
       (:func:`merges_what_is_pushed`), which takes none.
    7. Git identity: user.name and user.email configured.
    8. Remote exists: the sync remote is configured.
    9. API base: parse the forge API URL from remote, then require the
       token for its backend (:func:`forge_token`). A remote with no forge
       URL that merges what is pushed to it passes here with backend
       ``push``; one that is neither is refused.

    Returns:
        PreflightResult with ok=True if all checks pass.
    """
    # 1. Git repo
    git_dir_result = _git(repo_root, "rev-parse", "--git-dir", check=False)
    if git_dir_result.returncode != 0:
        return PreflightResult(ok=False, error="not a git repository")
    git_dir = Path(git_dir_result.stdout.strip())
    if not git_dir.is_absolute():
        git_dir = repo_root / git_dir

    # 2. Gate files
    pr_pending = git_dir / "PR_PENDING"
    sync_pending = git_dir / "TRACKER_SYNC_PENDING"
    if pr_pending.exists():
        return PreflightResult(
            ok=False,
            error=(
                f"a pull request is in flight: {PR_GATE_DESCRIPTION} exists. "
                "Wait until it is removed."
            ),
        )
    held, holder_msg = check_sync_gate_held(sync_pending)
    if held:
        return PreflightResult(ok=False, error=holder_msg)

    # 2b. Write access — sync needs to create branches in .git/refs/heads
    refs_heads = git_dir / "refs" / "heads"
    if refs_heads.is_dir() and not os.access(refs_heads, os.W_OK):
        return PreflightResult(
            ok=False,
            error="no write access to .git/refs/heads/ (wrong user?)",
        )

    # 3. Current branch
    branch_result = _git(repo_root, "branch", "--show-current", check=False)
    if branch_result.returncode != 0:
        return PreflightResult(
            ok=False,
            error="could not determine current branch (detached HEAD?)",
        )
    original_branch = branch_result.stdout.strip()

    # 4. No staged non-tracker files
    staged_result = _git(
        repo_root, "diff", "--cached", "--name-only", check=False
    )
    if staged_result.returncode == 0 and staged_result.stdout.strip():
        staged_files = staged_result.stdout.strip().splitlines()
        non_tracker = [
            f for f in staged_files if not _TRACKER_PATH_RE.match(f)
        ]
        if non_tracker:
            return PreflightResult(
                ok=False,
                error=(
                    f"staged non-tracker files: {', '.join(non_tracker)}. "
                    "Unstage them: sync commits tracker files only."
                ),
            )

    # 5. Dirty tracker files
    status_args = ["status", "--porcelain", "--"]
    status_args.extend(_TRACKER_PATHS)
    status_result = _git(repo_root, *status_args, check=False)
    changed_files: list[str] = []
    if status_result.returncode == 0 and status_result.stdout.strip():
        for line in status_result.stdout.strip().splitlines():
            # Porcelain format: XY filename
            fname = line[3:].strip()
            if fname:
                changed_files.append(fname)

    if not changed_files:
        return PreflightResult(
            ok=True,
            error="",
            repo_root=repo_root,
            git_dir=git_dir,
            original_branch=original_branch,
            changed_files=[],
        )

    # 5a. Pre-sync validation — catch dangling refs, cycles, etc.
    #     before data leaves the local machine.
    tracker_root = repo_root / ".agent"
    val_result = validate_all(tracker_root)
    if not val_result.ok:
        summary = "; ".join(val_result.errors[:5])
        if len(val_result.errors) > 5:
            summary += f" (and {len(val_result.errors) - 5} more)"
        return PreflightResult(
            ok=False,
            error=f"tracker validation failed: {summary}",
        )

    # 6. Credentials.  Both forges' tokens are resolved here; the effective
    #    push/API credential is selected by backend at step 9 (once the
    #    remote's host — hence the backend — is known).  The GitHub credential
    #    is the first of the config's ``sync.github_token_env`` variables that
    #    is set, and it is NOT interchangeable with FORGEJO_TOKEN — presenting
    #    the Codeberg token to github.com would 401, so the two are kept
    #    distinct.
    env_vars = _load_env(repo_root)
    github_names = github_token_names(repo_root)
    forgejo_token = forge_token("forgejo", env_vars, github_names)
    forgejo_user = env_vars.get("FORGEJO_USER") or os.environ.get(
        "FORGEJO_USER", ""
    )
    github_token = forge_token("github", env_vars, github_names)

    push_remote = sync_target(repo_root)[0] if remote is None else remote

    # Fail fast only when NO forge credential exists at all; the backend-specific
    # requirement (which token this origin actually needs) is enforced at step 9.
    # A remote that merges what is pushed to it takes no token; it is asked
    # what it is only on the two paths that used to end in an error (here, and
    # at step 9), so a sync to a forge makes no call it did not make before.
    by_push: bool | None = None
    if not forgejo_token and not github_token:
        by_push = merges_what_is_pushed(repo_root, push_remote)
        if not by_push:
            return PreflightResult(
                ok=False,
                error=no_forge_token_message(github_names),
            )

    # 7. Git identity
    name_result = _git(repo_root, "config", "user.name", check=False)
    email_result = _git(repo_root, "config", "user.email", check=False)
    if not name_result.stdout.strip() or not email_result.stdout.strip():
        return PreflightResult(
            ok=False,
            error=(
                "git identity not configured. Run:\n"
                '  git config --global user.name "Your Name"\n'
                '  git config --global user.email "you@example.com"'
            ),
        )

    # 8. Remote exists
    target_remote = push_remote
    remote_result = _git(
        repo_root, "remote", "get-url", "--", target_remote, check=False,
    )
    if remote_result.returncode != 0:
        return PreflightResult(
            ok=False, error=f"no remote '{target_remote}' configured",
        )

    # 9. API base from the sync remote.
    api_base = _detect_api_base(repo_root, push_remote)
    if not api_base:
        if by_push is None:
            by_push = shows_push_refs(repo_root, push_remote)
        if not by_push:
            return PreflightResult(
                ok=False, error=_not_a_forge_message(push_remote),
            )
        return PreflightResult(
            ok=True,
            repo_root=repo_root,
            git_dir=git_dir,
            original_branch=original_branch,
            changed_files=changed_files,
            push_remote=push_remote,
            backend=PUSH_BACKEND,
        )

    # Forge backend follows the resolved api_base (i.e. the origin host).
    backend = forge_backend(api_base)

    # Select the effective push/API credential by backend.  For GitHub, the PAT
    # authenticates as the password and the username is ignored, so the
    # conventional token-auth placeholder ``x-access-token`` is used.  The
    # result's ``forgejo_*`` fields carry the resolved forge credential for
    # either backend (the names are kept for backwards compatibility).
    if backend == "github":
        token = github_token
        forge_user = "x-access-token"
    else:
        token = forgejo_token
        forge_user = forgejo_user

    if not token:
        return PreflightResult(
            ok=False, error=missing_forge_token_message(backend, github_names),
        )

    return PreflightResult(
        ok=True,
        repo_root=repo_root,
        git_dir=git_dir,
        original_branch=original_branch,
        changed_files=changed_files,
        api_base=api_base,
        forgejo_user=forge_user,
        forgejo_token=token,
        push_remote=push_remote,
        backend=backend,
    )


_SYNC_BRANCH_PREFIX = "tracker-sync/"


def _sync_branch_names(repo_root: Path, remote: str) -> list[str]:
    """Every ``tracker-sync/*`` branch name visible under ``remote``.

    ``remote=""`` reads LOCAL branches, which is what the tests use and what a
    caller wants when it has already fetched. A non-empty remote reads that
    remote's tracking refs; the caller is responsible for fetching first, since
    pruning on a stale ref set would evaluate the predicate against an old base.
    """
    pattern = (
        f"refs/remotes/{remote}/{_SYNC_BRANCH_PREFIX}*"
        if remote
        else f"refs/heads/{_SYNC_BRANCH_PREFIX}*"
    )
    result = _git(
        repo_root, "for-each-ref", "--format=%(refname:short)", pattern,
        check=False,
    )
    if result.returncode != 0:
        return []
    names = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if remote:
        prefix = f"{remote}/"
        names = [n[len(prefix):] if n.startswith(prefix) else n for n in names]
    return names


def find_superseded_sync_branches(
    repo_root: Path,
    base_branch: str = "dev",
    remote: str = "origin",
) -> list[str]:
    """``tracker-sync/*`` branches whose merge into ``base_branch`` changes NOTHING.

    WHY THIS PREDICATE AND NOT "DOES THE FORGE SAY CONFLICT". Those are different
    questions and conflating them destroys data. A sync branch conflicts on the
    forge whenever it and ``dev`` both appended to one ``.ops`` file, because
    ``merge=union`` is a client-side driver the server does not read — that is
    true of a branch holding unique ops and of one holding none. Only "the merge
    result equals the base tree" distinguishes them, and only that licenses
    closing anything.

    WHY IT IS SAFE. The tree comparison is exact: if merging the branch produces
    the base's own tree, the branch contributes zero bytes, so closing its PR can
    lose nothing. A branch holding one line dev lacks yields a different tree and
    is never returned.

    FAILS SAFE, DELIBERATELY. ``git merge-tree --write-tree`` needs git >= 2.38;
    a missing base ref, a non-repo, or an old client all yield an EMPTY list
    rather than an exception or a guess. An undecidable predicate must not read
    as "superseded" — that would close PRs on the strength of a missing feature.

    Args:
        repo_root: Git repository root.
        base_branch: Branch the sync PRs target.
        remote: Remote whose tracking refs to read; ``""`` reads local branches.
            The caller must have fetched already.

    Returns:
        Sorted branch names, safe to close. Empty when undecidable.
    """
    if not repo_root.is_dir():
        # ``_git`` passes repo_root as subprocess cwd and raises on a missing
        # directory rather than returning non-zero, so the fail-safe contract
        # has to be honoured here rather than by reading a return code.
        return []

    base_ref = f"{remote}/{base_branch}" if remote else base_branch
    base_tree = _git(repo_root, "rev-parse", f"{base_ref}^{{tree}}", check=False)
    if base_tree.returncode != 0:
        return []
    want = base_tree.stdout.strip()
    if not want:
        return []

    superseded: list[str] = []
    for branch in _sync_branch_names(repo_root, remote):
        branch_ref = f"{remote}/{branch}" if remote else branch
        merged = _git(
            repo_root, "merge-tree", "--write-tree", base_ref, branch_ref,
            check=False,
        )
        if merged.returncode != 0:
            # A CONFLICT here is not a reason to prune — it is the ordinary
            # state of every stale sync branch on a client without the union
            # driver in play, and it says nothing about unique content.
            continue
        if merged.stdout.strip().splitlines()[:1] == [want]:
            superseded.append(branch)
    return sorted(superseded)


def prune_superseded_sync_branches(
    repo_root: Path,
    base_branch: str | None = None,
    *,
    dry_run: bool = True,
    api_base: str | None = None,
    token: str | None = None,
) -> list[str]:
    """Close the PR and delete the branch for each superseded sync branch.

    Both actions are best-effort and non-fatal: this is litter collection, and a
    forge hiccup must never fail the sync that called it. Returns the branches
    acted on (or that WOULD be acted on under ``dry_run``). The remote, and
    ``base_branch`` when None, are :func:`sync_target`'s.
    """
    remote, configured_branch = sync_target(repo_root)
    if base_branch is None:
        base_branch = configured_branch
    fetch = _git(repo_root, "fetch", "--", remote, base_branch, check=False)
    if fetch.returncode != 0:  # pragma: no cover - offline path
        _log("prune: fetch failed, skipping (stale refs would misjudge the base)")
        return []

    candidates = find_superseded_sync_branches(repo_root, base_branch, remote)
    if not candidates or dry_run:
        return candidates

    if api_base is None:
        api_base = _detect_api_base(repo_root, remote)
    if not api_base:
        # No forge: nothing to close, and the branch is removed with a push,
        # which holds only while the branch is still what the fetch showed.
        for branch in candidates:
            seen = _git(
                repo_root, "rev-parse", f"refs/remotes/{remote}/{branch}",
                check=False,
            ).stdout.strip()
            _git(
                repo_root, "push", "--quiet",
                f"--force-with-lease=refs/heads/{branch}:{seen}", "--",
                remote, f":refs/heads/{branch}", check=False,
            )
            _log(f"prune: removed superseded {branch} from {remote}")
        return candidates
    if token is None:
        token = forge_token(
            forge_backend(api_base), _load_env(repo_root),
            github_token_names(repo_root),
        )
    if not token:  # pragma: no cover - unauthenticated path
        _log("prune: no token available, reporting only")
        return candidates
    for branch in candidates:
        found = _find_open_pr(api_base, token, branch)
        if found is not None:
            _close_pr(api_base, token, found[0])
            _log(f"prune: closed PR #{found[0]} for superseded {branch}")
        _delete_remote_branch(api_base, token, branch)
    return candidates


def do_sync(
    repo_root: Path,
    preflight: PreflightResult,
    base_branch: str | None = None,
    ci_poll_interval: float = 10,
    ci_timeout: float = 300,
) -> SyncResult:
    """Execute the full sync workflow: commit → push → poll → merge.

    Through a remote that merges what is pushed to it (backend ``push``) the
    last three steps are that remote's: the commit is pushed and its word
    waited for (:func:`_merge_by_push`).

    Uses git plumbing (read-tree/write-tree/commit-tree) with a temporary
    index to build the sync commit on top of origin/dev without checking
    out a branch.  This prevents feature branch code from leaking into the
    tracker sync PR.  try/finally ensures gate file and temp index cleanup.

    Args:
        repo_root: Git repository root.
        preflight: Validated preflight result (must have ok=True).
        base_branch: Target branch for the PR (default: the config's
            ``sync.branch``, :func:`sync_target`).
        ci_poll_interval: Seconds between CI status polls.
        ci_timeout: Maximum seconds to wait for CI.

    Returns:
        SyncResult describing the outcome.
    """
    assert preflight.ok, "preflight must pass before calling do_sync"
    assert preflight.git_dir is not None
    if base_branch is None:
        base_branch = sync_target(repo_root)[1]

    # Initialize file logging (always on, 30-day retention).
    init_sync_log(repo_root)

    timestamp = time.strftime("%Y%m%d-%H%M%S")
    sync_branch = f"tracker-sync/{timestamp}"
    gate = SyncGate(preflight.git_dir / "TRACKER_SYNC_PENDING")
    file_count = len(preflight.changed_files)

    # Temporary index file for plumbing — avoids checkout, keeps working
    # tree on the feature branch.  Build the commit on top of origin/dev
    # so the PR diff contains *only* tracker ops, not feature branch code.
    tmp_index = str(preflight.git_dir / "tmp-sync-index")
    idx_env = {"GIT_INDEX_FILE": tmp_index}

    # Gate the destructive post-sync cleanup on whether the PR actually
    # merged.  When sync fails (push fails, CI fails, merge fails), the
    # local ops files in the working tree have NOT been propagated to
    # remote — running the ``checkout HEAD --`` reset and the
    # untracked-ops ``unlink`` would silently wipe every mutation in the
    # in-flight batch (including new-item ADD ops).  Set true only after
    # the merge call succeeds (WI-lufal).
    merge_succeeded = False

    # 0a. Acquire the sync gate atomically.  fcntl.flock on an open fd
    # closes the race window between preflight and do_sync (otherwise
    # concurrent _maybe_auto_sync calls could all pass preflight and push
    # duplicate PRs); the OS releases the lock unconditionally on
    # process exit so the gate can never leak across crashes.
    acquired, holder_msg = gate.try_acquire()
    if not acquired:
        return SyncResult(success=False, error=holder_msg, exit_code=1)

    # Suppress the reference-transaction recovery hook for the span of THIS
    # WHOLE SYNC, not merely its fetch: the span reaches from here to the
    # ``finally`` below and contains the CI poll (WI-pohir).
    #
    # The hook restores journalled-but-uncommitted ops as UNTRACKED files on ref
    # updates; during the fetch + ``merge --ff-only`` cleanup that collides with
    # the very fast-forward that commits them (the merge re-fires the hook via
    # its ORIG_HEAD write right before the overwrite check, so the restored
    # untracked file aborts the ff).
    #
    # This is a LOCK rather than a marker file, so it cannot outlive this
    # process (WI-gokuv). ``try_acquire`` returning False means an outer
    # ``auto-pr`` already holds it -- we then own nothing and ``release`` is a
    # no-op, so nesting inside ``auto-pr`` needs no extra bookkeeping.
    recover_lock = RecoverSuppressionLock(preflight.git_dir)
    recover_lock.try_acquire()

    try:
        # 0b. Fetch latest base branch (non-fatal if offline — we'll use
        #     the local ref which may be slightly stale but still correct).
        _git(
            repo_root, "fetch", "--", preflight.push_remote, base_branch,
            check=False,
        )

        # 1. Resolve base ref
        base_ref = f"{preflight.push_remote}/{base_branch}"
        rev_result = _git(
            repo_root, "rev-parse", base_ref, check=False,
        )
        if rev_result.returncode != 0:
            return SyncResult(
                success=False,
                error=f"cannot resolve {base_ref}: {rev_result.stderr.strip()}",
                exit_code=1,
            )
        base_sha = rev_result.stdout.strip()

        # 2. Populate temporary index from base tree
        read_result = _git(
            repo_root, "read-tree", base_sha,
            check=False, env=idx_env,
        )
        if read_result.returncode != 0:
            return SyncResult(
                success=False,
                error=f"read-tree failed: {read_result.stderr.strip()}",
                exit_code=1,
            )

        # 3. Stage tracker ops into the temporary index (additive-only —
        #    never stage a removal of an op-log absent from a stale working
        #    tree; INV-lovih)
        not_staged = _stage_tracker_ops_additive(repo_root, idx_env)

        # 4. Write tree from the temporary index
        write_result = _git(
            repo_root, "write-tree",
            check=False, env=idx_env,
        )
        if write_result.returncode != 0:
            return SyncResult(
                success=False,
                error=f"write-tree failed: {write_result.stderr.strip()}",
                exit_code=1,
            )
        tree_sha = write_result.stdout.strip()

        # 4a. Compose the PR/commit title.  Counting the synced op-lines and
        #     naming the most-touched item IDs makes each sync's title
        #     distinct and informative, so a forge-side title-similarity check
        #     does not reject consecutive syncs as duplicate submissions (see
        #     _format_sync_title).
        numstat_result = _git(
            repo_root, "diff", "--numstat", base_sha, tree_sha, "--",
            *_TRACKER_PATHS, check=False,
        )
        op_count = _sum_added_lines(numstat_result.stdout)
        sync_title = _format_sync_title(
            file_count, op_count, _short_item_ids(preflight.changed_files)
        )

        # 5. Build sign-off trailer (mirrors git commit -s)
        name_r = _git(repo_root, "config", "user.name", check=False)
        email_r = _git(repo_root, "config", "user.email", check=False)
        signoff = ""
        if name_r.returncode == 0 and email_r.returncode == 0:
            signoff = (
                f"\n\nSigned-off-by: "
                f"{name_r.stdout.strip()} <{email_r.stdout.strip()}>"
            )

        # 6. Create commit object (parent = base_sha)
        commit_msg = f"{sync_title}{signoff}"
        commit_result = _git(
            repo_root,
            "-c", "commit.gpgSign=false",
            "commit-tree", tree_sha, "-p", base_sha, "-m", commit_msg,
            check=False,
        )
        if commit_result.returncode != 0:
            return SyncResult(
                success=False,
                error=f"commit-tree failed: {commit_result.stderr.strip()}",
                exit_code=1,
            )
        commit_sha = commit_result.stdout.strip()
        # 7. Create branch ref pointing to the new commit
        ref_name = f"refs/heads/{sync_branch}"
        ref_result = _git(
            repo_root, "update-ref", ref_name, commit_sha,
            check=False,
        )
        if ref_result.returncode != 0:
            return SyncResult(
                success=False,
                error=f"update-ref failed: {ref_result.stderr.strip()}",
                exit_code=1,
            )

        # 7a. A remote that merges what is pushed to it: no pull request, no
        #     CI poll, no merge call. Its word decides, and the cleanup in the
        #     ``finally`` below is the same as after a merged pull request.
        if preflight.backend == PUSH_BACKEND:
            if not_staged:
                # A tree with no op in it would read below as "the remote
                # holds them already".
                return SyncResult(
                    success=False, exit_code=1,
                    error=f"the ops could not be staged: {not_staged}",
                )
            if tree_sha == _git(
                repo_root, "rev-parse", f"{base_sha}^{{tree}}", check=False,
            ).stdout.strip():
                # The remote's base holds these ops already (an earlier sync
                # that timed out here and merged there later): done, no push.
                merge_succeeded = True
                return SyncResult(
                    success=True, merged_sha=base_sha,
                    files_synced=file_count, exit_code=0,
                )
            outcome = _merge_by_push(
                repo_root, preflight, sync_branch, base_branch, commit_sha,
                idx_env, commit_msg, ci_poll_interval, ci_timeout,
            )
            merge_succeeded = outcome.success
            outcome.files_synced = file_count if outcome.success else 0
            return outcome

        # 8. (Gate file already created at step 0a.)

        # 9. Push with retries.  The GitHub write path pushes a normal branch
        #    (``refs/heads/…:refs/heads/…``) with no push options; Forgejo's
        #    AGit flow pushes to ``refs/for/…`` and passes the PR title +
        #    description as ``-o`` options (the AGit server opens the PR).
        push_title = sync_title
        if preflight.backend == "github":
            push_ref = f"refs/heads/{sync_branch}:refs/heads/{sync_branch}"
            push_opts: list[str] = []
        else:
            push_ref = (
                f"refs/heads/{sync_branch}:refs/for/{base_branch}/{sync_branch}"
            )
            push_opts = [
                "-o", f"title={push_title}",
                "-o", "description=Automated tracker data sync",
            ]
        push_success = False
        # The credential reaches git through the ENVIRONMENT of each push
        # process; the helper on the command line names two variables and
        # holds no value. A command line is readable by every local user
        # (``ps``, ``/proc/<pid>/cmdline``) for as long as the push runs; an
        # environment is readable by its owner only (WI-jizos; the shell
        # scripts' twin is ``scripts/lib/secret-args.sh``).
        cred_helper = _CREDENTIAL_HELPER
        cred_env = {
            _CRED_USER_VAR: preflight.forgejo_user,
            _CRED_TOKEN_VAR: preflight.forgejo_token,
        }

        for attempt in range(1, 4):
            push_result = _git(
                repo_root,
                "-c", f"credential.helper={cred_helper}",
                "push", *push_opts, "--", preflight.push_remote, push_ref,
                check=False,
                env=cred_env,
            )
            if push_result.returncode == 0:
                push_success = True
                break
            if attempt < 3:
                time.sleep(5)

        if not push_success:
            return SyncResult(
                success=False,
                error="push failed after 3 attempts",
                exit_code=1,
            )

        # 10. Open the PR.  GitHub: create it explicitly (POST /pulls) — the
        #     201 response carries the number + head SHA directly (head_sha ==
        #     the commit we just built, so no poll-for-PR is needed).  Forgejo:
        #     the AGit push already opened it; discover it after a brief delay.
        if preflight.backend == "github":
            pr_info = _create_pr(
                preflight.api_base,
                preflight.forgejo_token,
                head=sync_branch,
                base=base_branch,
                title=push_title,
                body="Automated tracker data sync",
            )
        else:
            time.sleep(2)
            pr_info = _find_open_pr(
                preflight.api_base,
                preflight.forgejo_token,
                sync_branch,
                title=push_title,
            )
        if pr_info is None:
            return SyncResult(
                success=False,
                error=f"could not find open PR for branch {sync_branch}",
                exit_code=1,
            )
        pr_num, head_sha = pr_info

        # 11. Record PR number in gate body (for diagnostic messages
        # if another process tries to acquire the gate).
        gate.update_pr(pr_num)

        # 12. Poll CI (with hung-run retry)
        max_hung_retries = 2
        hung_backoff = 30  # seconds; shorter than auto-pr (tracker CI is fast)
        ci_result = ""
        for hung_attempt in range(max_hung_retries + 1):
            ci_result = _poll_ci(
                preflight.api_base,
                preflight.forgejo_token,
                head_sha,
                poll_interval=ci_poll_interval,
                timeout=ci_timeout,
                backend=preflight.backend,
            )
            if ci_result != "stale_pending":
                break
            if hung_attempt >= max_hung_retries:
                break
            # Hung-run retry: close PR, wait, repush to trigger fresh CI
            wait_secs = hung_backoff * (2 ** hung_attempt)
            _log(
                f"stale-pending retry {hung_attempt + 1}/{max_hung_retries}: "
                f"closing PR #{pr_num}, waiting {wait_secs}s, repushing"
            )
            _close_pr(preflight.api_base, preflight.forgejo_token, pr_num)
            time.sleep(wait_secs)
            # Repush (force) to trigger a new CI run on a fresh PR.  This
            # stale-pending retry only runs on the Forgejo backend — GitHub
            # posts one long-lived ``pending`` commit-status, so ``_poll_ci``
            # never returns ``"stale_pending"`` there and this loop
            # body is inert.  ``push_opts`` therefore carries the AGit ``-o``
            # options here.
            push_result = _git(
                repo_root,
                "-c", f"credential.helper={cred_helper}",
                "push", *push_opts, "--", preflight.push_remote, push_ref,
                check=False,
                env=cred_env,
            )
            if push_result.returncode != 0:  # pragma: no cover
                return SyncResult(
                    success=False,
                    pr_number=pr_num,
                    error="repush failed after stale-pending retry",
                    exit_code=1,
                )
            time.sleep(2)
            pr_info = _find_open_pr(
                preflight.api_base,
                preflight.forgejo_token,
                sync_branch,
                title=push_title,
            )
            if pr_info is None:  # pragma: no cover
                return SyncResult(
                    success=False,
                    error="could not find PR after stale-pending repush",
                    exit_code=1,
                )
            pr_num, head_sha = pr_info
            gate.update_pr(pr_num)

        if ci_result == "failure":
            return SyncResult(
                success=False,
                pr_number=pr_num,
                error="CI failed",
                exit_code=1,
            )
        if ci_result == "timeout":
            return SyncResult(
                success=False,
                pr_number=pr_num,
                error=f"CI timed out after {ci_timeout}s",
                exit_code=2,
            )
        if ci_result == "stale_pending":
            return SyncResult(
                success=False,
                pr_number=pr_num,
                error=(
                    f"CI hung: no jobs started after "
                    f"{max_hung_retries + 1} attempts"
                ),
                exit_code=3,
            )

        # 13. Rebase if dev advanced during CI polling
        # Re-fetch origin/dev; if it moved since step 1, rebuild the
        # sync commit on the new base and force-push so the PR is
        # mergeable.  This prevents "head behind base branch" 405s.
        _git(
            repo_root, "fetch", "--", preflight.push_remote, base_branch,
            check=False,
        )
        new_base_result = _git(
            repo_root, "rev-parse", base_ref, check=False,
        )
        new_base_sha = (
            new_base_result.stdout.strip()
            if new_base_result.returncode == 0
            else base_sha
        )
        if new_base_sha != base_sha:
            _log(
                f"dev advanced during CI "
                f"({base_sha[:8]}→{new_base_sha[:8]}), rebasing"
            )
            # Rebuild: read new base tree → stage ops → write → commit
            rb_read = _git(
                repo_root, "read-tree", new_base_sha,
                check=False, env=idx_env,
            )
            if rb_read.returncode != 0:
                _log(
                    f"read-tree failed during rebase "
                    f"({rb_read.stderr.strip()}), "
                    f"proceeding with original commit"
                )
            if rb_read.returncode == 0:
                # Additive-only staging here too (INV-lovih): the rebase
                # re-reads a *newer* base that may hold even more op-logs.
                _stage_tracker_ops_additive(repo_root, idx_env)
                rb_tree = _git(
                    repo_root, "write-tree",
                    check=False, env=idx_env,
                )
                if rb_tree.returncode == 0:
                    rb_commit = _git(
                        repo_root,
                        "-c", "commit.gpgSign=false",
                        "commit-tree", rb_tree.stdout.strip(),
                        "-p", new_base_sha, "-m", commit_msg,
                        check=False,
                    )
                    if rb_commit.returncode == 0:
                        new_sha = rb_commit.stdout.strip()
                        _git(
                            repo_root, "update-ref",
                            ref_name, new_sha,
                            check=False,
                        )
                        # Force-push the rebased branch
                        _git(
                            repo_root,
                            "-c", f"credential.helper={cred_helper}",
                            "push", "--force", "--",
                            preflight.push_remote, push_ref,
                            check=False,
                            env=cred_env,
                        )
                        _log("rebased and force-pushed sync branch")
                        # Brief delay for the forge to process the push
                        time.sleep(3)

        # 14. Merge PR (with retries for status check propagation)
        # After CI passes, the required commit status may take a few
        # seconds to propagate.  Retry the merge cascade on 405 responses.
        slug_match = re.search(r"/repos/(.+)$", preflight.api_base)
        repo_slug = slug_match.group(1) if slug_match else ""

        # The 6-attempt loop also absorbs GitHub's async ``mergeable``
        # computation: a merge attempted while ``mergeable`` is still
        # null returns 405, which _merge_pr reports as "not merged" and this
        # loop retries — treating null as "unknown, retry" rather than
        # "not mergeable".
        merged = False
        for merge_attempt in range(1, 7):
            merged = _merge_pr(
                preflight.api_base, preflight.forgejo_token, pr_num,
                backend=preflight.backend,
            )
            if merged:
                break
            if merge_attempt < 6:
                _log(
                    f"merge attempt {merge_attempt}/6 failed, "
                    f"retrying in 10s..."
                )
                time.sleep(10)

        if not merged:
            return SyncResult(
                success=False,
                pr_number=pr_num,
                error="merge failed after retries (status checks or divergence)",
                exit_code=1,
            )

        merge_succeeded = True

        # GitHub leaves the head branch on the server after merge (AGit never
        # created one); delete it to keep the scoped Lamport branch set small.
        if preflight.backend == "github":
            _delete_remote_branch(
                preflight.api_base, preflight.forgejo_token, sync_branch
            )

        # Construct the human-facing PR URL.  GitHub's web PR path is singular
        # (``/pull/N``) under github.com — NOT the api.github.com host embedded
        # in api_base; Forgejo/Gitea use ``/pulls/N`` under the forge host.
        if preflight.backend == "github":
            pr_url = f"https://github.com/{repo_slug}/pull/{pr_num}"
        else:
            base_url_match = re.match(r"(https?://[^/]+)/", preflight.api_base)
            base_url = (
                base_url_match.group(1)
                if base_url_match
                else "https://codeberg.org"
            )
            pr_url = f"{base_url}/{repo_slug}/pulls/{pr_num}"

        return SyncResult(
            success=True,
            pr_number=pr_num,
            pr_url=pr_url,
            files_synced=file_count,
            exit_code=0,
        )

    finally:
        # Cleanup — plumbing approach never leaves the original branch,
        # so ops files remain in the working tree regardless of outcome.
        # Release the sync gate (idempotent; OS would also auto-release
        # on process exit, but this lets concurrent waiters proceed
        # immediately and removes the lock file body).
        gate.release()

        # Remove temporary index file
        tmp_index_path = Path(tmp_index)
        if tmp_index_path.exists():
            tmp_index_path.unlink()

        # Fetch latest remote ref (non-fatal).
        _git(
            repo_root, "fetch", "--", preflight.push_remote, base_branch,
            check=False,
        )

        # If we're sitting on the base branch itself, fast-forward it to
        # origin/dev so the synced ops files become tracked.  Without this the
        # ops files remain "untracked" in the working tree and
        # pending_sync_lines() counts them again on the next call, so the
        # pending-line count grows with every sync cycle.
        #
        # ff-only is correct on BOTH backends, INCLUDING GitHub's rebase-merge.
        # It fast-forwards local dev onto origin/dev, and origin/dev is always a
        # DESCENDANT of local dev: local dev sits at ``base`` (the plumbing
        # approach commits only to a detached sync branch — do_sync never moves
        # the base branch ref), and the merge — whether GitHub's rebase or
        # Forgejo's (which ALSO rebases these PRs: its ff-only silently no-ops
        # on the branchless AGit PR and _merge_pr falls through to rebase) —
        # replays the sync commit onto origin/dev's tip, which itself descends
        # from ``base``.  So the merge rewriting the sync-commit SHA does not
        # make local dev diverge: base → origin/dev is a fast-forward on both
        # forges.  ff-only is also the SAFE choice — it aborts non-
        # destructively on genuine divergence (e.g. real local commits on dev),
        # whereas ``reset --hard`` would silently discard both those commits and
        # any unstaged edit to a tracked NON-ops file (preflight only rejects
        # STAGED non-tracker files), which the ops-only INV-dalup snapshot does
        # not restore.
        #
        # The cleanup is safe IFF the synced PR actually merged — that's the
        # only state where origin/dev contains the ops content this overwrites
        # locally with.  When sync failed (``merge_succeeded`` is False) the
        # ``checkout HEAD --`` reset and the untracked ``unlink`` would silently
        # wipe local-only mutations that never made it to remote (WI-lufal).
        #
        # The synced ops files may be in one of two states:
        # - **Untracked** (new items): must be removed before merge, otherwise
        #   git refuses to overwrite them.
        # - **Modified** (updates to existing items): must be reset to HEAD
        #   content before merge, otherwise git refuses to overwrite dirty
        #   tracked files.
        # Both resets are path-scoped to the ops dirs, so unrelated non-ops
        # working-tree edits are untouched and ff-only carries them forward.
        if preflight.original_branch == base_branch and merge_succeeded:
            # Snapshot every ops file on disk BEFORE the destructive
            # reset/unlink so mutations written in the ``git add`` → cleanup
            # race window survive the merge (see _union_restore_ops below;
            # INV-dalup).
            ops_snapshot = _snapshot_ops_files(repo_root)

            # Reset tracked ops files to HEAD (handles modified files).
            # ``git checkout HEAD -- <paths>`` silently ignores untracked files
            # and is scoped to the ops dirs, so non-ops edits are safe.
            co_result = _git(
                repo_root,
                "checkout", "HEAD", "--",
                *_OPS_PATHS,
                check=False,
            )
            if co_result.returncode != 0:
                _log(
                    f"checkout HEAD failed during cleanup: "
                    f"{co_result.stderr.strip()}"
                )
            # Remove untracked ops files (new items created this session that
            # aren't on the local branch yet).
            untracked = _git(
                repo_root,
                "ls-files", "--others", "--exclude-standard", "--",
                *_OPS_PATHS,
                check=False,
            )
            if untracked.returncode == 0 and untracked.stdout.strip():
                for fpath in untracked.stdout.strip().splitlines():
                    full = repo_root / fpath
                    if full.is_file():
                        try:
                            full.unlink()
                        except OSError as exc:
                            _log(
                                f"failed to remove {fpath}: {exc}"
                            )
            ff_result = _git(
                repo_root,
                "merge", "--ff-only",
                f"{preflight.push_remote}/{base_branch}",
                check=False,
            )
            if ff_result.returncode != 0:
                _log(
                    f"ff-only merge failed during cleanup: "
                    f"{ff_result.stderr.strip()}"
                )
            # Re-apply any post-snapshot ops the reset/unlink/merge discarded
            # — lossless op-block union for modified files, recreate for new
            # items that never reached the sync commit (INV-dalup).
            _union_restore_ops(ops_snapshot)

        # Delete sync branch ref (non-fatal)
        _git(repo_root, "branch", "-D", sync_branch, check=False)

        # Re-enable the recovery hook (a no-op if an outer auto-pr owns it).
        recover_lock.release()
