# SPDX-License-Identifier: MPL-2.0
"""Where ``htrac sync`` finds a GitHub token, and what it says when it finds none.

With the built-in ``sync.github_token_env`` the order is ``HG_GITHUB_TOKEN``
(hypergumbo's), then ``GITHUB_TOKEN``, then ``GH_TOKEN``; each from ``.env``
and then the environment, a name earlier in the list winning wherever it is
set. No program is started (``gh auth token`` is suggested in the message
instead). The key itself, its absent value and its readers:
``test_github_token_env.py``.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from hypergumbo_tracker import sync

_GITHUB = ("HG_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")


@pytest.fixture(autouse=True)
def _no_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*_GITHUB, "FORGEJO_TOKEN"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("name", _GITHUB)
def test_each_name_alone_from_the_environment(
    name: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(name, f"tok-{name}")
    assert sync.forge_token("github", {}, _GITHUB) == f"tok-{name}"
    assert sync.forge_token("forgejo", {}, _GITHUB) == ""


@pytest.mark.parametrize("name", _GITHUB)
def test_each_name_alone_from_dotenv(name: str) -> None:
    assert sync.forge_token("github", {name: f"tok-{name}"}, _GITHUB) == f"tok-{name}"


def test_hg_github_token_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _GITHUB:
        monkeypatch.setenv(name, f"tok-{name}")
    assert sync.forge_token("github", {}, _GITHUB) == "tok-HG_GITHUB_TOKEN"


def test_github_token_before_gh_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "a")
    monkeypatch.setenv("GH_TOKEN", "b")
    assert sync.forge_token("github", {}, _GITHUB) == "a"


def test_an_earlier_name_wins_wherever_it_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HG_GITHUB_TOKEN in the environment beats GITHUB_TOKEN in .env, and the
    reverse placement too: the name decides, not the source."""
    monkeypatch.setenv("HG_GITHUB_TOKEN", "hg-env")
    assert sync.forge_token("github", {"GITHUB_TOKEN": "gh-file"}, _GITHUB) == "hg-env"
    monkeypatch.delenv("HG_GITHUB_TOKEN")
    monkeypatch.setenv("GITHUB_TOKEN", "gh-env")
    assert sync.forge_token("github", {"HG_GITHUB_TOKEN": "hg-file"}, _GITHUB) == "hg-file"


def test_dotenv_before_environment_for_one_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "env")
    assert sync.forge_token("github", {"GH_TOKEN": "file"}, _GITHUB) == "file"


def test_messages_name_every_place_looked() -> None:
    none = sync.no_forge_token_message(_GITHUB)
    for message in (none, sync.missing_forge_token_message("github", _GITHUB)):
        for name in _GITHUB:
            assert name in message
        assert ".env" in message and "environment" in message
        assert "gh auth token" in message  # where the value can come from
    assert "FORGEJO_TOKEN" in none
    forgejo = sync.missing_forge_token_message("forgejo", _GITHUB)
    assert "FORGEJO_TOKEN" in forgejo
    assert "gh auth token" not in forgejo


def test_messages_point_at_the_env_file_not_an_export() -> None:
    """An ``export`` lasts only as long as its shell: after a reboot or in a
    new terminal sync finds no token again. The repository's ``.env`` is read
    on every run, so the messages give the line to put there, with the
    first configured name, and never suggest ``export``."""
    none = sync.no_forge_token_message(_GITHUB)
    github = sync.missing_forge_token_message("github", _GITHUB)
    forgejo = sync.missing_forge_token_message("forgejo", _GITHUB)
    for message in (none, github, forgejo):
        assert re.search(r"export +[A-Z_]+=", message) is None  # no export command
        assert "outlasts a reboot" in message
    assert "HG_GITHUB_TOKEN=<token>" in github and "HG_GITHUB_TOKEN=<token>" in none
    assert "FORGEJO_TOKEN=<token>" in forgejo and "FORGEJO_TOKEN=<token>" in none
    own = sync.missing_forge_token_message("github", ("MY_TOKEN",))
    assert "MY_TOKEN=<token>" in own and "gh auth token" not in own


def test_setup_check_accepts_gh_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from helpers import make_test_config_dict
    from hypergumbo_tracker.models import _parse_config_dict
    from hypergumbo_tracker.setup import _check_sync_prerequisites

    config = _parse_config_dict(
        make_test_config_dict(sync={"github_token_env": list(_GITHUB)}),
    )

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # noqa: S607
    subprocess.run(
        ["git", "-C", str(tmp_path), "remote", "add", "origin",  # noqa: S607
         "https://github.com/o/r.git"], check=True,
    )
    without = _check_sync_prerequisites(tmp_path / ".agent", tmp_path, config)
    assert any("GH_TOKEN" in d for d in without.details)
    monkeypatch.setenv("GH_TOKEN", "t")
    with_token = _check_sync_prerequisites(tmp_path / ".agent", tmp_path, config)
    assert not any("token" in d for d in with_token.details)
