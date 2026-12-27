# SPDX-License-Identifier: AGPL-3.0-or-later
"""The three places this package sends to the network or starts a program.

WHY ONE MODULE. hypergumbo checks its own security claims by analysing its own
source (``docs/hypergumbo.claims.yaml``, ``SECURITY.md``). A claim such as
"data the analysed repository chose does not reach a network send" is a
statement about every path to a send, so a send that is meant to exist has to
be a NAMED place a claim can permit, with bounds a reader can check, and not
one more call somewhere in the package. These are those places, one zone each:

``social_record_send`` (:func:`send_record`)
    POSTs one signed record to one relay through the onion router's SOCKS proxy. Reached
    by ``social publish --via-onion`` and ``social evidence ... --via-onion``.
``social_nested_run`` (:func:`run_own_dead_code`)
    Starts hypergumbo's own ``dead-code-maybe`` on a directory, as a child
    process. Reached by ``social dead-code`` and ``social evidence dead-code``.
``social_mirror_fetch`` (:func:`mirror_git`)
    Starts git to clone or fast-forward a mirror. Reached by ``social pull``.

HOW A CLAIM SEES THEM. Each function calls core's ``_safety_zone_barrier()``
first, as every wrapper in ``hypergumbo_core.safety_zones`` does. The
self-catalogue declares that call a sanitizer, which makes the function a
zone sink the analysis records and does not descend through; the sink files
are ``docs/hypergumbo-self-catalog/social_*_sinks.yaml``. They live here and
not in core because core may not import, depend on or name this package
(``hypergumbo_core.plugin_commands``).

THE BARRIER PROVES NOTHING BY ITSELF: it is a no-op when it runs. What a
permitted zone permits is what its function refuses to do, and that is code:
each function below raises ``SafetyZoneViolation`` before sending or
launching when its bound does not hold (``tests/test_zones.py``). The same
test file holds that no other module of the package imports a sending or
launching library, the SOCKS client (``socks5.py``, which only
:func:`send_record` calls) and the relay aside.

THE RELAY IS NOT HERE. ``hypergumbo-social-relay`` is a separate program with
its own entry point; it serves HTTP and commits and pushes with git, and the
claims do not cover it. It shares :func:`outside_git` and nothing else.
"""

from __future__ import annotations

import os
import subprocess  # nosec B404 - the two launches this package makes are below
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

from hypergumbo_core.safety_zones import SafetyZoneViolation, _safety_zone_barrier

from . import socks5
from .envelope import EnvelopeError, serialize, verify_envelope
from .lists import is_onion_v3

__all__ = [
    "GIT_SAFETY",
    "MIRROR_GIT_SUBCOMMANDS",
    "RECORD_PATH",
    "SEED_VIEWS",
    "MirrorTimeout",
    "mirror_git",
    "outside_git",
    "run_own_dead_code",
    "send_record",
]

#: The one path a record is POSTed to.
RECORD_PATH = "/envelope"

#: ``dead-code-maybe --seeds`` views the social commands offer; the child is
#: started with one of these and no other text in that position.
SEED_VIEWS = ("production", "entrypoints", "tests", "exports", "all")

#: The git subcommands reading a mirror needs: clone it, fetch it, check that
#: the fetch is a fast-forward, move to it. Nothing that writes to a remote
#: and nothing that changes configuration.
MIRROR_GIT_SUBCOMMANDS = frozenset({"clone", "fetch", "merge-base", "reset"})

#: Given to every git this module starts, before the subcommand: only https
#: and local paths as transports, no submodule recursion, no hooks.
GIT_SAFETY = (
    "-c", "protocol.allow=never",
    "-c", "protocol.https.allow=always",
    "-c", "protocol.file.allow=always",
    "-c", "submodule.recurse=false",
    "-c", "core.hooksPath=/dev/null",
)

#: What :func:`mirror_git` raises when git outlives its timeout.
MirrorTimeout = subprocess.TimeoutExpired

Poster = Callable[..., Tuple[int, str]]


def send_record(
    envelope: Mapping[str, Any], relay_address: str, proxy: Tuple[str, int],
    credentials: Tuple[str, str], *, timeout: float = 120.0,
    poster: Optional[Poster] = None,
) -> Tuple[int, str]:
    """POST ``envelope`` to ``http://<relay_address>/envelope`` through the
    SOCKS proxy; return (HTTP status, response text).

    REFUSES, before anything is sent: an envelope that is not a valid,
    correctly signed record (so what leaves is what the signer was shown and
    signed, and nothing assembled afterwards), and an address that is not a
    well-formed v3 onion address (so the record goes to an onion service
    through the proxy and to no host a name could resolve to). The path is
    fixed. Raises OSError when the relay cannot be reached. ``poster`` stands
    in for the SOCKS client (``socks5.post``) in tests; nothing else in the
    package names that client.
    """
    _safety_zone_barrier()
    try:
        verified = verify_envelope(dict(envelope))
    except EnvelopeError as exc:
        raise SafetyZoneViolation(
            f"refusing to send a record that does not verify: {exc}") from exc
    if not is_onion_v3(relay_address):
        raise SafetyZoneViolation(
            f"refusing to send a record to {relay_address!r}: not a v3 onion address")
    post = socks5.post if poster is None else poster
    return post(proxy, relay_address, RECORD_PATH, serialize(verified), credentials,
                timeout=timeout)


def run_own_dead_code(
    repo: Path, config_home: Path, seeds: str,
) -> "subprocess.CompletedProcess[str]":
    """Run ``hypergumbo dead-code-maybe REPO --format json --seeds SEEDS`` as a
    child process whose catalogue home is under ``config_home``; return the
    finished process (the caller reads its exit code and output).

    REFUSES, before anything is started: a ``seeds`` that is not one of
    :data:`SEED_VIEWS`, and a ``repo`` that is not an existing directory. The
    argument list is otherwise fixed: this interpreter, ``-m hypergumbo_core``,
    the command, the directory's absolute path.

    THE CHILD STARTS IN NO REPOSITORY (``tool_path.neutral_directory``).
    ``python -m`` puts the working directory first on ``sys.path``, and an
    inherited one is wherever the user typed the command, very often the
    repository being analysed: a ``hypergumbo_core`` package planted there
    would run in place of this one. So the two paths the child is given are
    made absolute first; relative, they would name other directories there.
    """
    _safety_zone_barrier()
    from hypergumbo_core.tool_path import neutral_directory

    if seeds not in SEED_VIEWS:
        raise SafetyZoneViolation(
            f"refusing to start dead-code-maybe with seed view {seeds!r}: "
            f"not one of {', '.join(SEED_VIEWS)}")
    if not repo.is_dir():
        raise SafetyZoneViolation(
            f"refusing to start dead-code-maybe on {repo}: not a directory")
    env = dict(os.environ, XDG_CONFIG_HOME=str(config_home.resolve()))
    return subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
        [sys.executable, "-m", "hypergumbo_core", "dead-code-maybe", str(repo.resolve()),
         "--format", "json", "--seeds", seeds],
        env=env, cwd=neutral_directory(), capture_output=True, text=True, check=False)


def outside_git(environ: Mapping[str, str]) -> Tuple[str, Dict[str, str]]:
    """(the git to start, the environment to start it in), by core's rule for
    every launch: an absolute path found on a ``PATH`` with no relative entry
    and outside the declared repository. Raises OSError when there is none."""
    from hypergumbo_core.tool_path import outside_environment, resolve_outside

    git, refused = resolve_outside("git", None, environ)
    if git is None:
        raise OSError("git was not found on PATH" + (f" ({refused})" if refused else ""))
    return git, outside_environment(None, environ)


def mirror_git(*args: str, cwd: Optional[Path] = None, timeout: float = 300.0) -> str:
    """Run ``git <args>`` and return what it printed; with no ``cwd``, in no
    repository (``tool_path.neutral_directory``), so a path such a call names
    must be absolute.

    NOTHING OF THE READER'S HOME REACHES IT. The configuration files are
    switched off by name, and git is also given no home: it reads
    ``$XDG_CONFIG_HOME/git/attributes`` (or ``~/.config/git/attributes``)
    whatever the configuration says, and an attribute there can rewrite the
    bytes of what it checks out. ``* text working-tree-encoding=UTF-16``
    does: every record then reads "not a JSON document" and the pull
    installs nothing. (A line-ending attribute does not: a record is one
    line with no line feed.) A ``~/.netrc`` login for the source's host is
    out of reach the same way.

    REFUSES, before anything is started: a first argument that is not one of
    :data:`MIRROR_GIT_SUBCOMMANDS` (so no option can come before the
    subcommand and undo :data:`GIT_SAFETY`, and nothing is pushed or
    configured). Raises OSError when git fails or is not found, and
    :data:`MirrorTimeout` when it outlives ``timeout``.
    """
    _safety_zone_barrier()
    from hypergumbo_core.tool_path import neutral_directory

    if not args or args[0] not in MIRROR_GIT_SUBCOMMANDS:
        raise SafetyZoneViolation(
            f"refusing to start git subcommand {args[0] if args else None!r}: not one of "
            f"{', '.join(sorted(MIRROR_GIT_SUBCOMMANDS))}")
    git, env = outside_git(os.environ)
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=os.devnull, HOME=neutral_directory())
    env.pop("XDG_CONFIG_HOME", None)
    done = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
        [git, *GIT_SAFETY, *args],
        cwd=neutral_directory() if cwd is None else cwd, env=env, timeout=timeout,
        capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise OSError((done.stderr or done.stdout).strip() or f"git {args[0]} failed")
    return done.stdout.strip()
