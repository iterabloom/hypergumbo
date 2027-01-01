# SPDX-License-Identifier: MPL-2.0
"""Who is acting, and which config says so: the three answers the tracker's
authority checks rest on.

* :func:`config_source`: the file the tracker's config is read from, the
  host-protected one where root has set it up;
* :func:`resolve_actor`, with :func:`agent_patterns_for`: whether the account
  running this process is a person or an agent;
* :func:`is_person`: whether an op was written by a person.

They are a module of their own, with what only they use, so that a change to
any of them is a change to this file, which the repository's owner approves.
``signing.py`` trusts a signature by the same three. What they call to find the
repository (``store._find_git_dir``) and the protected config
(``protected_config``) stays where it is.

Everything else about roles, such as the words a reader sees
(``models.role_label``), is presentation and stays in ``models.py``.
"""

from __future__ import annotations

import fnmatch
import os
import pwd
from pathlib import Path

import yaml

TEMPLATE_NAME = "config.yaml.template"

DEFAULT_AGENT_PATTERNS: tuple[str, ...] = ("*_agent",)

#: The stored spelling of the person role in ``by`` (ADR-0067 decision 2).
PERSON = "human"
#: The stored spelling of the agent role.
AGENT = "agent"


def _repo_root_for_config_dir(config_dir: Path) -> Path | None:
    """Git toplevel containing ``config_dir``, or None outside a repo.

    **The ``resolve()`` is load-bearing security, not tidiness.**
    ``_find_git_dir`` walks ``current.parent`` until it stops changing, which
    for a RELATIVE path is ``Path('.')`` — so it never sees the ``.git`` one
    level up and returns None. ``load_config`` treats None as "outside a repo"
    and falls through to the in-repo config, which is the file the agent can
    write. Since the agent controls its own argv, without the ``resolve()``
    ``--tracker-root ./.agent`` alone would bypass the whole protected-config
    layer. Resolving first collapses that case into the absolute one, leaving None to mean only
    what it is documented to mean: genuinely outside any git repository.

    Lazy import: ``store`` imports this module, so a top-level import here
    would close a cycle.
    """
    from hypergumbo_tracker.store import _find_git_dir

    git_dir = _find_git_dir(config_dir.resolve())
    return git_dir.parent if git_dir is not None else None


def config_source(
    config_dir: Path, *, protected_root: Path | None = None
) -> Path | None:
    """The file ``load_config`` reads for ``config_dir``, or None for the
    built-in defaults.

    Loading chain:
    0. ``/etc/hypergumbo-tracker/<repo-id>*/config.yaml`` — HOST-PROTECTED. When
       the host root exists at all, this layer is authoritative and the in-repo
       config is ignored entirely; a repo with no config under it raises
       ``ProtectedConfigError`` rather than falling back. See
       ``protected_config`` for why absence is fatal (silent fallback is the
       downgrade attack) and why the in-repo file cannot be protected by
       permissions.
    1. config.yaml (gitignored, owned by a person) — if it exists, use it
    2. config.yaml.template (tracked, shared governance) — fallback
    3. Built-in defaults — if neither exists (returns None)

    This is a fallback chain (not a merge): whichever file is found first
    is used in its entirety. It is one function so that every reader of the
    config, including the commands that run before a valid config exists
    (``agent_patterns_for``), takes the same file.

    ``protected_root`` exists so tests can point the host layer at a tmp_path.
    It is NEVER read from the environment — the agent controls its own
    environment, so an env-redirectable root would reopen the hole.
    """
    from hypergumbo_tracker.protected_config import (
        PROTECTED_ROOT,
        find_protected_config,
        missing_config_error,
        protection_enabled,
    )

    root = PROTECTED_ROOT if protected_root is None else protected_root
    if protection_enabled(root):
        repo_root = _repo_root_for_config_dir(config_dir)
        if repo_root is not None:
            protected = find_protected_config(repo_root, root)
            if protected is None:
                raise missing_config_error(repo_root, root)
            return protected

    for name in ("config.yaml", TEMPLATE_NAME):
        candidate = config_dir / name
        if candidate.is_file():
            return candidate
    return None


def _is_protected_source(source: Path | None, protected_root: Path | None) -> bool:
    """Whether ``config_source`` chose the host-protected config."""
    from hypergumbo_tracker.protected_config import PROTECTED_ROOT

    root = PROTECTED_ROOT if protected_root is None else protected_root
    return source is not None and source.is_relative_to(root)


def agent_patterns_for(
    config_dir: Path, *, protected_root: Path | None = None
) -> list[str]:
    """``actor_resolution.agent_usernames`` from the file ``config_source``
    names, read without validating the rest of it.

    For the commands that decide who may act before a valid config can be
    loaded: ``init`` (nothing exists yet), ``setup`` and ``configure`` (the
    config may be the thing being repaired), and setup's ownership guard. Any
    other source lets the agent choose its own role: reading the in-repo file
    on a protected host would let the agent pass the check by writing a
    config whose patterns match nobody (history: WI-furub).

    The built-in default is returned when there is no file, when the host is
    protected and this repository has no protected config (or two), and when
    the file is unreadable or does not hold a non-empty list: never the in-repo
    file in place of a missing protected one.
    """
    from hypergumbo_tracker.protected_config import ProtectedConfigError

    default = list(DEFAULT_AGENT_PATTERNS)
    try:
        source = config_source(config_dir, protected_root=protected_root)
    except ProtectedConfigError:
        return default
    if source is None:
        return default
    try:
        with open(source) as f:
            raw = yaml.safe_load(f)
    except (yaml.YAMLError, OSError):
        return default
    actor_res = raw.get("actor_resolution") if isinstance(raw, dict) else None
    configured = (
        actor_res.get("agent_usernames") if isinstance(actor_res, dict) else None
    )
    if isinstance(configured, list) and configured:
        return [str(p) for p in configured]
    return default


def is_person(by: object) -> bool:
    """Whether an op's ``by`` is the person role.

    The one place the stored spelling is compared: authority checks, the
    tie-break between equal clocks and the scrutiny policies all ask this,
    so they cannot disagree about a missing or unexpected value (which is
    never a person).
    """
    return by == PERSON


def resolve_actor(agent_patterns: list[str] | None = None) -> tuple[str, str]:
    """Resolve the current OS user to (by, actor) tuple.

    Returns:
        (by, actor) where by is ``AGENT`` or ``PERSON`` (stored as "human")
        and actor is the OS username.

    The resolution is based on os.getuid() — non-forgeable. The username
    is matched against glob patterns from config (default: ["*_agent"]).
    If the username matches any pattern, the actor is an agent; otherwise a
    person.
    """
    if agent_patterns is None:
        agent_patterns = ["*_agent"]

    uid = os.getuid()
    pw_entry = pwd.getpwuid(uid)
    username = pw_entry.pw_name

    for pattern in agent_patterns:
        if fnmatch.fnmatch(username, pattern):
            return (AGENT, username)
    return (PERSON, username)
