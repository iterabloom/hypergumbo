# SPDX-License-Identifier: AGPL-3.0-or-later
"""The package cache as a ref: published on the machine that holds the repository,
taken on each machine that runs for it.

A run installs from a directory of wheels the machine mounts into every step
(``scripts/build-ci-cache`` builds it, and each run's ``cache-check`` step checks it
against the checkout before trusting it). The machines that run for the worker have no
path to each other and none to the internet when it is down, but every one of them
fetches from the repository. So the cache travels as a commit at ``refs/cache/wheels``:
the directory, as it stands, with no history.

* :func:`publish` is run on the repository's machine, by whoever built the cache. It
  writes the ref with ``git update-ref``: no client may push under ``refs/cache``, and
  no hook runs for it.
* :func:`take` is run by a runner. It makes a fresh directory from the commit and swaps
  it into place, keeping the one before, so a run never sees a half-written cache.

WHAT IS REFUSED, both ways: a directory, or a commit, holding anything but plain files
and directories. A link in the cache would be a path of the runner's own machine,
mounted into every step.

A cache that does not match a checkout is not this module's concern: ``cache-check``
finds it in the run and the run says so. This only carries what was built.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from . import gitio
from .config import load, share_state

REF = "refs/cache/wheels"
_IDENTITY = {"GIT_AUTHOR_NAME": "homelab cache", "GIT_AUTHOR_EMAIL": "cache@homelab.invalid",
             "GIT_COMMITTER_NAME": "homelab cache",
             "GIT_COMMITTER_EMAIL": "cache@homelab.invalid"}
_PLAIN = ("100644", "100755")


class CacheError(RuntimeError):
    """The directory, or the commit, is not a cache that can be carried."""


def key_of(directory: Path) -> str:
    """The key the builder left in a cache directory, or ``""``."""
    try:
        return (directory / "KEY").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _check_directory(directory: Path) -> None:
    if not key_of(directory):
        raise CacheError(f"{directory} holds no cache: no KEY file "
                         "(scripts/build-ci-cache writes one when a build is complete)")
    wheels = directory / "wheels"
    if not wheels.is_dir() or not any(wheels.iterdir()):
        raise CacheError(f"{directory} holds no wheels")
    for root, dirs, files in os.walk(directory):
        for name in dirs + files:
            path = Path(root) / name
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise CacheError(f"{path} is not a plain file or directory")


def publish(repo: Path, directory: Path) -> tuple[str, bool]:
    """Make ``refs/cache/wheels`` in ``repo`` a commit holding ``directory``; the commit,
    and whether it is a new one."""
    _check_directory(directory)
    with tempfile.TemporaryDirectory() as scratch:
        env = {**os.environ, **_IDENTITY, "GIT_INDEX_FILE": str(Path(scratch) / "index"),
               "GIT_WORK_TREE": str(directory), "GIT_DIR": str(repo)}
        for command in (["add", "--all", "--force", "."], ["write-tree"]):
            done = subprocess.run(  # noqa: S603 -- git on PATH; the arguments are ours
                ["git", *command], cwd=directory, env=env, capture_output=True,  # noqa: S607
                text=True, check=False)
            if done.returncode != 0:
                raise CacheError(f"git {command[0]}: {done.stderr.strip()}")
        tree = done.stdout.strip()
    before = gitio.resolve(repo, REF)
    if before and gitio.resolve(repo, f"{before}^{{tree}}") == tree:
        return before, False
    commit = gitio.run(repo, "commit-tree", tree, "-m",
                       f"package cache {key_of(directory)[:12]}",
                       env={**os.environ, **_IDENTITY})
    if commit.returncode != 0:
        raise CacheError(f"git commit-tree: {commit.stderr.strip()}")
    gitio.git(repo, "update-ref", REF, commit.stdout.strip())
    return commit.stdout.strip(), True


def take(repo: Path, commit: str, directory: Path) -> str:
    """Make ``directory`` the cache ``commit`` (an object of ``repo``) holds; its key.

    The directory is filled beside its place and renamed into it when complete. What
    was there is kept as ``<directory>.previous``, one deep.
    """
    listing = gitio.git(repo, "ls-tree", "-r", "-t", commit)
    for line in listing.split("\n"):
        mode, kind, _rest = (line.split(None, 2) + ["", "", ""])[:3]
        if not ((kind == "blob" and mode in _PLAIN) or (kind == "tree" and mode == "040000")):
            raise CacheError(f"the cache commit {commit[:12]} holds something that is not a "
                             f"plain file or directory: {line}")
    directory.parent.mkdir(parents=True, exist_ok=True)
    fresh = Path(tempfile.mkdtemp(prefix=directory.name + ".new-", dir=directory.parent))
    try:
        archive = subprocess.run(  # noqa: S603 -- git on PATH; the arguments are ours
            ["git", "-C", str(repo), "archive", "--format=tar", commit],  # noqa: S607
            capture_output=True, check=False)
        if archive.returncode != 0:
            raise CacheError(f"git archive: {archive.stderr.decode(errors='replace').strip()}")
        unpack = subprocess.run(  # noqa: S603 -- tar on PATH, into our own fresh directory
            ["tar", "-xf", "-", "-C", str(fresh)], input=archive.stdout,  # noqa: S607
            capture_output=True, check=False)
        if unpack.returncode != 0:
            raise CacheError(f"tar: {unpack.stderr.decode(errors='replace').strip()}")
        key = key_of(fresh)
        if not key:
            raise CacheError(f"the cache commit {commit[:12]} holds no KEY file")
        os.chmod(fresh, 0o755)  # noqa: S103 -- the steps that read it need not be root
        previous = directory.with_name(directory.name + ".previous")
        shutil.rmtree(previous, ignore_errors=True)
        if directory.exists():
            directory.rename(previous)
        fresh.rename(directory)
        return key
    finally:
        shutil.rmtree(fresh, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="publish-cache",
        description="Publish this machine's package cache as refs/cache/wheels, for the "
                    "machines that run for the worker to fetch.")
    parser.add_argument("--dir", type=Path, default=None,
                        help="the cache directory (default: the settings' cache_dir)")
    args = parser.parse_args(argv)
    share_state()
    config = load()
    directory = args.dir or (Path(config.cache_dir) if config.cache_dir else None)
    if directory is None:
        print("publish-cache: the settings name no cache_dir, and --dir was not given",
              file=sys.stderr)
        return 2
    try:
        commit, new = publish(config.repo, directory)
    except CacheError as error:
        print(f"publish-cache: {error}", file=sys.stderr)
        return 1
    print(f"publish-cache: {REF} is {commit[:12]}, cache key {key_of(directory)[:12]} "
          f"({'published' if new else 'unchanged'})")
    return 0
