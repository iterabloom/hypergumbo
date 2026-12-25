# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fetching relay mirrors and Git sources: whole git repositories, over HTTPS,
never over Tor.

ONE PATH FOR BOTH. A Git source (``sources.toml``) is an ordinary repository
that holds signed records at the paths a relay's mirror does, with no relay
behind it. It goes through the same :func:`sync_mirror` as a relay's mirror, so
everything below that says "mirror" holds for a source too. A repository listed
both ways, or by several relays, is fetched once. Both are only read: nothing
here pushes.

WHOLE MIRRORS ONLY. A reader clones a relay's mirror once and fetches it after
that, always the whole repository and never one author's path, so the fetch
says nothing about whom the reader follows. This is also why reads do not need
Tor: what a reader downloads is the same for every reader. Clones are cached
under ``$XDG_CACHE_HOME/hypergumbo/social/mirrors/<sha256(url)[:16]>/``. A
clone is made beside its place, as ``.partial``, and renamed into it; that
rename, and the removal of a ``.partial`` an earlier run left, are core's
``cache_rename`` and ``cache_rmtree``, which refuse any path outside
``mirrors/``.

ANY ONE MIRROR IS ENOUGH. :func:`sync_all` tries every listed mirror and source
and reports each failure; the pull goes ahead with whichever answered, and
fails only when none did.

REWRITTEN HISTORY IS REFUSED. A relay only ever appends commits, and a source's
published branch is held to the same rule. When a fetched
mirror's head does not descend from the cached head, its history was rewritten,
which can mean a mirror quietly dropping posts. That mirror is refused for the
run (reported, not merged) and the cache is left as it was; a user who trusts
the rewrite deletes that mirror's cache directory and pulls again, which
re-clones it. Re-cloning by itself would make a rewrite invisible.

GIT IS RUN WITH ITS PROTOCOLS PINNED: only ``https`` and ``file`` are allowed
(``protocol.allow=never`` plus per-protocol exceptions), submodules are never
fetched, and the user's global and system git configuration is not read
(``GIT_CONFIG_NOSYSTEM``, ``GIT_CONFIG_GLOBAL=/dev/null``), so a credential
helper or URL rewrite in it cannot attach the user's identity to a fetch.
``GIT_TERMINAL_PROMPT=0`` keeps a mirror that asks for a password from hanging.
"""

from __future__ import annotations

import hashlib
import os
import subprocess  # nosec B404 - git is the transport for mirrors
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

from hypergumbo_core.safety_zones import (
    SafetyZoneViolation,
    cache_mkdir,
    cache_rename,
    cache_rmtree,
)

from .lists import Relay, Source

__all__ = ["MirrorResult", "mirror_cache", "outside_git", "sync_all", "sync_mirror"]

_GIT_SAFETY = (
    "-c", "protocol.allow=never",
    "-c", "protocol.https.allow=always",
    "-c", "protocol.file.allow=always",
    "-c", "submodule.recurse=false",
    "-c", "core.hooksPath=/dev/null",
)


@dataclass(frozen=True)
class MirrorResult:
    url: str
    path: Optional[Path]  # the synced checkout, or None if it failed
    detail: str


def mirror_cache(cache_root: Path, url: str) -> Path:
    """The cache directory for ``url``."""
    return cache_root / "mirrors" / hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


def outside_git(environ: Mapping[str, str]) -> Tuple[str, Dict[str, str]]:
    """The git to start, by its absolute path, and the environment to start it in.

    THE PROGRAM IS NEVER TAKEN FROM WHERE THE COMMAND IS TYPED. Started by its
    bare name, git is whatever the inherited ``PATH`` finds first, and a
    relative entry (``bin``, ``.``) is looked up from the working directory:
    the directory the user typed the command in, or the relay's store. So the
    program is resolved the way core resolves every program it starts
    (``hypergumbo_core.tool_path``): over a ``PATH`` without relative entries
    and without entries inside a repository the run has declared, and the
    child is given that same ``PATH``. Raises OSError when no git is left.
    """
    from hypergumbo_core.tool_path import outside_environment, resolve_outside

    git, refused = resolve_outside("git", None, environ)
    if git is None:
        raise OSError("git was not found on PATH" + (f" ({refused})" if refused else ""))
    return git, outside_environment(None, environ)


def _git(*args: str, cwd: Optional[Path] = None, timeout: float = 300.0) -> str:
    """Run git; with no ``cwd``, in no repository (``tool_path.neutral_directory``),
    so a path such a call names must be absolute."""
    from hypergumbo_core.tool_path import neutral_directory

    git, env = outside_git(os.environ)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull)
    done = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
        [git, *_GIT_SAFETY, *args],
        cwd=neutral_directory() if cwd is None else cwd, env=env, timeout=timeout,
        capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise OSError((done.stderr or done.stdout).strip() or f"git {args[0]} failed")
    return done.stdout.strip()


def sync_mirror(url: str, cache_root: Path) -> Path:
    """Clone or fast-forward ``url``'s cache; return the checkout. Raises OSError,
    or SafetyZoneViolation when a leftover ``.partial`` leads out of ``mirrors/``."""
    path = mirror_cache(cache_root, url)
    if not (path / ".git").is_dir():
        mirrors = cache_root / "mirrors"
        cache_mkdir(mirrors, parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".partial")
        cache_rmtree(tmp, mirrors, missing_ok=True)
        _git("clone", "--quiet", "--no-recurse-submodules", "--", url,
             os.path.abspath(tmp))
        cache_rename(tmp, path, mirrors)
        return path
    _git("fetch", "--quiet", "origin", "HEAD", cwd=path)
    try:
        _git("merge-base", "--is-ancestor", "HEAD", "FETCH_HEAD", cwd=path)
    except OSError as exc:
        raise OSError(
            f"history was rewritten upstream; refusing it (delete {path} to accept "
            f"the new history)") from exc
    _git("reset", "--quiet", "--hard", "FETCH_HEAD", cwd=path)
    return path


def sync_all(relays: Sequence[Relay], cache_root: Path,
             sources: Sequence[Source] = ()) -> Tuple[List[MirrorResult], int]:
    """Sync every relay's mirror, then every Git source, each distinct URL once;
    (results, number that succeeded)."""
    urls = [relay.mirror for relay in relays if relay.mirror]
    urls += [source.url for source in sources]
    results = []
    for url in dict.fromkeys(urls):
        try:
            path = sync_mirror(url, cache_root)
        except (OSError, subprocess.TimeoutExpired, SafetyZoneViolation) as exc:
            results.append(MirrorResult(url, None, str(exc)))
        else:
            results.append(MirrorResult(url, path, "ok"))
    return results, sum(1 for r in results if r.path is not None)
