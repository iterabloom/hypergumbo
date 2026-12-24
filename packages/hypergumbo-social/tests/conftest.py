# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared fixtures: an isolated XDG home and real shipped overlays as samples."""

from __future__ import annotations

from pathlib import Path

import hypergumbo_core
import pytest

_CORE = Path(hypergumbo_core.__file__).parent

#: A shipped file per family that its own loader accepts (the families test
#: pins that each one validates, so a renamed file fails loudly).
SAMPLE_FILES = {
    "dataflow_patterns": "dataflow_patterns/python.yaml",
    "frameworks": "frameworks/flask.yaml",
    "function_summaries": "function_summaries/python_django.yaml",
    "io_primitives": "io_primitives_overlays/go-web-frameworks.yaml",
    "library_signatures": "library_signatures/go.yaml",
    "taint_sanitizers": "taint_sanitizers/encryption.yaml",
    "taint_sinks": "taint_sinks/code_execution.yaml",
    "taint_sources": "taint_sources/crypto.yaml",
}


def sample_overlay(family: str) -> str:
    """The text of a shipped, loadable overlay for ``family``."""
    return (_CORE / SAMPLE_FILES[family]).read_text(encoding="utf-8")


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
