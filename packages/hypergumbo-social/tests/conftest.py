# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared fixtures: an isolated XDG home and a fresh identity in it.

This folder is not a Python package: the tracker's test folder is one, named
``tests``, and two packages of that name cannot be collected in one pytest run.
Shared helpers and samples are in ``social_helpers.py``, imported by that name.
"""

from __future__ import annotations

import pytest


@pytest.fixture
def xdg(tmp_path, monkeypatch):
    """Point XDG_CONFIG_HOME and XDG_CACHE_HOME into tmp_path; return the config root."""
    config = tmp_path / "config"
    cache = tmp_path / "cache"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache))
    return config


@pytest.fixture
def identity(xdg):
    """A fresh identity in the isolated home."""
    from hypergumbo_social.identity import create_identity
    from hypergumbo_social.paths import identity_path

    return create_identity(identity_path())


@pytest.fixture(autouse=True)
def _cwd_outside_the_checkout(tmp_path, monkeypatch):
    """Every test runs in its own empty directory.

    Mirror sync and the relay run ``git fetch`` and ``git reset --hard``. A
    lost ``cwd=`` argument would otherwise point them at the checkout the
    tests run from and discard its uncommitted work.
    """
    work = tmp_path / "cwd"
    work.mkdir()
    monkeypatch.chdir(work)
