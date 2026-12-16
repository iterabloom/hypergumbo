# SPDX-License-Identifier: MPL-2.0
"""Which environment variables ``htrac sync`` reads a GitHub token from.

``sync.github_token_env`` lists them, first set wins. A config without the
key (hypergumbo's: its AGENTS.md lets scripts use ``HG_GITHUB_TOKEN`` and no
other GitHub variable) reads ``HG_GITHUB_TOKEN`` alone; the built-in defaults
add the names GitHub's own tools read, ``GITHUB_TOKEN`` and ``GH_TOKEN``.
Sync's preflight, its branch prune and setup's check 22 all read the list from
the config, so a ``GITHUB_TOKEN`` exported for other tools is never sent from
a repository whose config leaves the key out.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from helpers import make_test_config_dict
from hypergumbo_tracker import sync
from hypergumbo_tracker.models import (
    _DEFAULT_CONFIG_RAW,
    ConfigValidationError,
    _parse_config_dict,
)
from hypergumbo_tracker.setup import _check_sync_prerequisites

_REPO_ROOT = Path(__file__).resolve().parents[3]
_TEMPLATE = _REPO_ROOT / ".agent" / "tracker" / "config.yaml.template"
_ALL = ("HG_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN", "FORGEJO_TOKEN", "MY_TOKEN")


@pytest.fixture(autouse=True)
def _no_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ALL:
        monkeypatch.delenv(name, raising=False)


def _done(stdout: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["git"], 0, stdout, "")


def _hypergumbo_raw() -> dict[str, Any]:
    raw: dict[str, Any] = yaml.safe_load(_TEMPLATE.read_text())
    return raw


def _github_repo(path: Path, raw: dict[str, Any]) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)  # noqa: S607
    subprocess.run(
        ["git", "-C", str(path), "remote", "add", "origin",  # noqa: S607
         "https://github.com/o/r.git"], check=True,
    )
    tracker = path / ".agent" / "tracker"
    tracker.mkdir(parents=True)
    (tracker / "config.yaml").write_text(yaml.dump(raw))
    return path


class TestTheKey:
    def test_absent_is_hg_github_token_alone(self) -> None:
        cfg = _parse_config_dict(make_test_config_dict())
        assert cfg.sync_github_token_env == ("HG_GITHUB_TOKEN",)

    def test_hypergumbo_s_template_leaves_it_out(self) -> None:
        raw = _hypergumbo_raw()
        assert "github_token_env" not in (raw.get("sync") or {})
        assert _parse_config_dict(raw).sync_github_token_env == ("HG_GITHUB_TOKEN",)

    def test_built_in_defaults_add_github_s_names(self) -> None:
        cfg = _parse_config_dict(_DEFAULT_CONFIG_RAW)
        assert cfg.sync_github_token_env == ("HG_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")

    def test_configured_names(self) -> None:
        cfg = _parse_config_dict(make_test_config_dict(
            sync={"github_token_env": ["MY_TOKEN", "_X2"]},
        ))
        assert cfg.sync_github_token_env == ("MY_TOKEN", "_X2")

    @pytest.mark.parametrize("value", [
        "GH_TOKEN", [], ["BAD-NAME"], ["1ST"], [""], [3], ["A B"], ["A=B"],
        ["$(id)"],
    ])
    def test_invalid_values_are_refused(self, value: object) -> None:
        with pytest.raises(ConfigValidationError, match=r"sync\.github_token_env"):
            _parse_config_dict(make_test_config_dict(sync={"github_token_env": value}))


class TestTheReaders:
    def test_the_configured_names_alone_are_read(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("GITHUB_TOKEN", "gh")
        assert sync.forge_token("github", {}, ("HG_GITHUB_TOKEN",)) == ""
        assert sync.forge_token("github", {}, ("MY_TOKEN", "GITHUB_TOKEN")) == "gh"
        monkeypatch.setenv("MY_TOKEN", "mine")
        assert sync.forge_token("github", {}, ("MY_TOKEN", "GITHUB_TOKEN")) == "mine"

    def test_forgejo_is_forgejo_token_whatever_the_list(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("FORGEJO_TOKEN", "f")
        assert sync.forge_token("forgejo", {}, ("MY_TOKEN",)) == "f"

    def test_messages_name_the_configured_names(self) -> None:
        names = ("MY_TOKEN",)
        missing = sync.missing_forge_token_message("github", names)
        none = sync.no_forge_token_message(names)
        for message in (missing, none):
            assert "MY_TOKEN" in message
            assert "GITHUB_TOKEN" not in message
        assert "FORGEJO_TOKEN" in none

    def test_the_repository_s_list(self, tmp_path: Path) -> None:
        repo = _github_repo(tmp_path / "hg", _hypergumbo_raw())
        assert sync.github_token_names(repo) == ("HG_GITHUB_TOKEN",)
        assert sync.github_token_names(tmp_path / "none") == (
            "HG_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN",
        )
        broken = tmp_path / "broken" / ".agent" / "tracker"
        broken.mkdir(parents=True)
        (broken / "config.yaml").write_text("statuses: [")
        assert sync.github_token_names(tmp_path / "broken") == ("HG_GITHUB_TOKEN",)


class TestHypergumboTemplateWithOnlyGithubToken:
    """The review's case: hypergumbo's config, only GITHUB_TOKEN set."""

    @pytest.fixture()
    def repo(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        monkeypatch.setenv("GITHUB_TOKEN", "must-not-be-used")
        return _github_repo(tmp_path / "repo", _hypergumbo_raw())

    def test_preflight_finds_no_token(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        git_dir = repo / ".git"
        answers = iter([
            str(git_dir), "dev\n", "", " M .agent/tracker/.ops/.WI-t.ops\n",
            "T\n", "t@t\n", "https://github.com/o/r.git\n",
        ])
        monkeypatch.setattr(sync, "_git", lambda *a, **k: _done(next(answers)))
        monkeypatch.setattr(sync, "_load_env", lambda _r: {})
        monkeypatch.setattr(
            sync, "_detect_api_base", lambda *_a: "https://api.github.com/repos/o/r",
        )
        result = sync.preflight_check(repo)
        assert not result.ok
        assert result.error is not None
        assert "looked for HG_GITHUB_TOKEN, FORGEJO_TOKEN)" in result.error
        assert "GH_TOKEN" not in result.error  # no hint to set an unread name

    def test_prune_presents_no_token(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        used: list[str] = []
        monkeypatch.setattr(sync, "_load_env", lambda _r: {})
        monkeypatch.setattr(
            sync, "_detect_api_base", lambda *_a: "https://api.github.com/repos/o/r",
        )
        monkeypatch.setattr(sync, "_find_open_pr", lambda *a, **k: None)
        monkeypatch.setattr(
            sync, "_delete_remote_branch", lambda _a, t, _b: used.append(t) or True,
        )
        monkeypatch.setattr(
            sync, "find_superseded_sync_branches", lambda *a, **k: ["tracker-sync/x"],
        )
        monkeypatch.setattr(sync, "_git", lambda *a, **k: _done(""))
        sync.prune_superseded_sync_branches(repo, dry_run=False)
        assert used == []
        monkeypatch.setenv("HG_GITHUB_TOKEN", "hg")  # the configured name is read
        sync.prune_superseded_sync_branches(repo, dry_run=False)
        assert used == ["hg"]

    def test_setup_check_reports_no_token(self, repo: Path) -> None:
        cfg = _parse_config_dict(_hypergumbo_raw())
        result = _check_sync_prerequisites(repo / ".agent", repo, cfg)
        token_lines = [d for d in result.details if "token" in d]
        assert token_lines
        assert all("GITHUB_TOKEN, " not in d for d in token_lines)
