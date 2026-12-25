# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where hypergumbo-social keeps its files: one function per location.

Every location is derived from hypergumbo-core's own XDG resolution
(:func:`hypergumbo_core.catalogue_home.user_catalogue_home`) rather than
re-derived here, so the social files and the catalogue channels they install
into cannot end up in two different homes. ``environ`` and ``home`` are
injectable for the same reason core's are: tests never touch the real
``~/.config``.

Layout::

    $XDG_CONFIG_HOME/hypergumbo/social/identity.key   signing key (0600)
    $XDG_CONFIG_HOME/hypergumbo/social/role           "person" (default) or "agent"
    $XDG_CONFIG_HOME/hypergumbo/social/delegation.json an agent key's delegations
    $XDG_CONFIG_HOME/hypergumbo/social/follows.toml   followed author keys
    $XDG_CONFIG_HOME/hypergumbo/social/relays.toml    the user's relay list
    $XDG_CONFIG_HOME/hypergumbo/social/sources.toml   the user's Git sources
    $XDG_CONFIG_HOME/hypergumbo/social/policy.toml    the install policy (optional)
    $XDG_CONFIG_HOME/hypergumbo/social/adopted.toml   assertions adopted one by one
    $XDG_CACHE_HOME/hypergumbo/social/mirrors/        cloned relay mirrors and Git sources
    $XDG_CACHE_HOME/hypergumbo/social/store/          every valid record pulled
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping, Optional

from hypergumbo_core.catalogue_home import user_catalogue_home

__all__ = [
    "adopted_path",
    "cache_dir",
    "catalogue_home",
    "delegation_path",
    "follows_path",
    "identity_path",
    "policy_path",
    "relays_path",
    "role_path",
    "social_dir",
    "sources_path",
    "store_dir",
]

Env = Optional[Mapping[str, str]]


def catalogue_home(environ: Env = None, home: Optional[Path] = None) -> Path:
    """``$XDG_CONFIG_HOME/hypergumbo/``: where the ``<family>.d/`` channels live."""
    return Path(user_catalogue_home(environ, home))


def social_dir(environ: Env = None, home: Optional[Path] = None) -> Path:
    """``$XDG_CONFIG_HOME/hypergumbo/social/``."""
    return catalogue_home(environ, home) / "social"


def identity_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The signing key file."""
    return social_dir(environ, home) / "identity.key"


def follows_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The follow list."""
    return social_dir(environ, home) / "follows.toml"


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


def role_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """The role this key signs in."""
    return social_dir(environ, home) / "role"


def delegation_path(environ: Env = None, home: Optional[Path] = None) -> Path:
    """An agent key's delegation chain."""
    return social_dir(environ, home) / "delegation.json"
