# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where hypergumbo-social keeps its files: one function per location.

Every configuration location is derived from hypergumbo-core's own XDG
resolution (:func:`hypergumbo_core.catalogue_home.user_catalogue_home`)
rather than re-derived here, so the social files and the catalogue channels
they install into cannot end up in two different homes. The cache locations are
resolved here, from ``$XDG_CACHE_HOME`` (:func:`cache_dir`). ``environ`` and ``home``
are injectable for the same reason core's are: tests never touch the real
``~/.config``.

Layout::

    $XDG_CONFIG_HOME/hypergumbo/social/identity.private.key  signing key (0600): never shared
    $XDG_CONFIG_HOME/hypergumbo/social/identity.public.key   its public half, a copy for people to read
    $XDG_CONFIG_HOME/hypergumbo/social/role           "person" (default) or "agent"
    $XDG_CONFIG_HOME/hypergumbo/social/delegation.json an agent key's delegations
    $XDG_CONFIG_HOME/hypergumbo/social/follows.toml   followed author keys
    $XDG_CONFIG_HOME/hypergumbo/social/refused.toml   refused keys
    $XDG_CONFIG_HOME/hypergumbo/social/relays.toml    the user's relay list
    $XDG_CONFIG_HOME/hypergumbo/social/sources.toml   the user's Git sources
    $XDG_CONFIG_HOME/hypergumbo/social/policy.toml    the install policy (optional)
    $XDG_CONFIG_HOME/hypergumbo/social/adopted.toml   assertions adopted one by one
    $XDG_CONFIG_HOME/hypergumbo/social/locked.toml    installed files the reader locked
    $XDG_CONFIG_HOME/hypergumbo/social/offers.toml    answers to questions asked once
    $XDG_CONFIG_HOME/hypergumbo/social/scheduled-pull.toml  the note a failed scheduled pull leaves
    $XDG_CACHE_HOME/hypergumbo/social/mirrors/        cloned relay mirrors and Git sources
    $XDG_CACHE_HOME/hypergumbo/social/store/          every valid record pulled
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping, Optional

from hypergumbo_core.catalogue_home import user_catalogue_home

__all__ = [
    "OLD_PRIVATE_KEY_NAME",
    "PRIVATE_KEY_NAME",
    "PUBLIC_KEY_NAME",
    "adopted_path",
    "cache_dir",
    "catalogue_home",
    "delegation_path",
    "follows_path",
    "identity_path",
    "offers_path",
    "policy_path",
    "public_key_path",
    "relays_path",
    "role_path",
    "social_dir",
    "sources_path",
    "store_dir",
]

Env = Optional[Mapping[str, str]]

#: The two key files. A private seed and a public key are both 64 hex
#: characters on one line, so the NAME is what tells a person which of the two
#: may be given out.
PRIVATE_KEY_NAME = "identity.private.key"
PUBLIC_KEY_NAME = "identity.public.key"
#: What the private key file was called before it said so. A folder holding
#: only this name is refused with the rename to run (``identity.py``).
OLD_PRIVATE_KEY_NAME = "identity.key"


def catalogue_home(environ: Env = None, home: Optional[Path] = None) -> Path:
    """``$XDG_CONFIG_HOME/hypergumbo/``: where the ``<family>.d/`` channels live."""
    return Path(user_catalogue_home(environ, home))


def social_dir(environ: Env = None, home: Optional[Path] = None) -> Path:
    """``$XDG_CONFIG_HOME/hypergumbo/social/``."""
    return catalogue_home(environ, home) / "social"


def identity_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The signing key file: the PRIVATE half, which never leaves the machine."""
    return social_dir(environ, home) / PRIVATE_KEY_NAME


def public_key_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The public key, written once by ``social init`` for people to copy.
    Nothing reads it: the public key is always derived from the private one."""
    return social_dir(environ, home) / PUBLIC_KEY_NAME


def follows_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The follow list."""
    return social_dir(environ, home) / "follows.toml"


def offers_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The answers to the questions ``social`` asks once (``lists.py``, OFFERS)."""
    return social_dir(environ, home) / "offers.toml"


def scheduled_failure_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The note a failed scheduled pull leaves (``lists.py``, SCHEDULED-PULL
    FAILURES)."""
    return social_dir(environ, home) / "scheduled-pull.toml"


def relays_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The relay list."""
    return social_dir(environ, home) / "relays.toml"


def sources_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The list of Git sources."""
    return social_dir(environ, home) / "sources.toml"


def cache_dir(environ: Env = None, home: Optional[Path] = None) -> Path:
    """``$XDG_CACHE_HOME/hypergumbo/social/``, or ``~/.cache/...`` without it."""
    env = os.environ if environ is None else environ
    base = env.get("XDG_CACHE_HOME")
    root = Path(base) if base else (home or Path.home()) / ".cache"
    return root / "hypergumbo" / "social"


def store_dir(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The local store of pulled records, laid out like a mirror."""
    return cache_dir(environ, home) / "store"


def refused_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The refused-keys list (``refused.toml``), beside the follow list."""
    return follows_path(environ, home).with_name("refused.toml")


def policy_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The install policy."""
    return social_dir(environ, home) / "policy.toml"


def adopted_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The list of adopted assertions."""
    return social_dir(environ, home) / "adopted.toml"


def locked_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The installed files the reader locked (``lists.read_locked``)."""
    return social_dir(environ, home) / "locked.toml"


def role_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The role this key signs in."""
    return social_dir(environ, home) / "role"


def delegation_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """An agent key's delegation chain."""
    return social_dir(environ, home) / "delegation.json"
