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
under ``$XDG_CACHE_HOME/hypergumbo/social/mirrors/<sha256(url)[:16]>/``.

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
import shutil
import subprocess  # nosec B404 - git is the transport for mirrors
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from .lists import Relay, Source

__all__ = ["MirrorResult", "mirror_cache", "sync_all", "sync_mirror"]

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


def _git(*args: str, cwd: Optional[Path] = None, timeout: float = 300.0) -> str:
    env = dict(os.environ)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull)
    done = subprocess.run(  # noqa: S603  # nosec B603 B607 - fixed argv, no shell
        ["git", *_GIT_SAFETY, *args],  # noqa: S607 - git from PATH, like every git call here
        cwd=cwd, env=env, timeout=timeout,
        capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise OSError((done.stderr or done.stdout).strip() or f"git {args[0]} failed")
    return done.stdout.strip()


def sync_mirror(url: str, cache_root: Path) -> Path:
    """Clone or fast-forward ``url``'s cache; return the checkout. Raises OSError."""
    path = mirror_cache(cache_root, url)
    if not (path / ".git").is_dir():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".partial")
        shutil.rmtree(tmp, ignore_errors=True)
        _git("clone", "--quiet", "--no-recurse-submodules", "--", url, str(tmp))
        os.replace(tmp, path)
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
        except (OSError, subprocess.TimeoutExpired) as exc:
            results.append(MirrorResult(url, None, str(exc)))
        else:
            results.append(MirrorResult(url, path, "ok"))
    return results, sum(1 for r in results if r.path is not None)
