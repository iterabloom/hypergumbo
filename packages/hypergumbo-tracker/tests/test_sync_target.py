# SPDX-License-Identifier: MPL-2.0
"""``htrac sync`` takes its remote and base branch from the config's ``sync``.

A fixture repository whose only remote is ``upstream`` and whose branch is
``main`` must sync, count pending ops and pass setup's remote check against
``upstream/main``; a config without the section (hypergumbo's) keeps
``origin`` and ``dev``.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml

from helpers import make_test_config, make_test_config_dict
from hypergumbo_tracker import sync
from hypergumbo_tracker.models import (
    _DEFAULT_CONFIG_RAW,
    ConfigValidationError,
    _parse_config_dict,
)
from hypergumbo_tracker.setup import _check_sync_prerequisites

_REPO_ROOT = Path(__file__).resolve().parents[3]
_UPSTREAM_MAIN = {"remote": "upstream", "branch": "main"}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True,
    ).stdout


def _write_config(repo: Path, **overrides: Any) -> None:
    tracker = repo / ".agent" / "tracker"
    tracker.mkdir(parents=True, exist_ok=True)
    (tracker / "config.yaml").write_text(yaml.dump(make_test_config_dict(**overrides)))


@pytest.fixture()
def upstream_repo(tmp_path: Path) -> Path:
    """A repo on ``main`` whose one remote, ``upstream``, has ``main`` pushed."""
    bare = tmp_path / "upstream.git"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "T")
    _git(repo, "remote", "add", "upstream", str(bare))
    _write_config(repo, sync=_UPSTREAM_MAIN)
    (repo / "README").write_text("x\n")
    _git(repo, "add", "README")
    _git(repo, "commit", "-qm", "base")
    _git(repo, "push", "-q", "upstream", "main")
    return repo


class TestSyncKeys:
    def test_absent_section_keeps_origin_and_dev(self) -> None:
        cfg = _parse_config_dict(make_test_config_dict())
        assert (cfg.sync_remote, cfg.sync_branch) == ("origin", "dev")

    def test_built_in_defaults_are_origin_and_main(self) -> None:
        cfg = _parse_config_dict(_DEFAULT_CONFIG_RAW)
        assert (cfg.sync_remote, cfg.sync_branch) == ("origin", "main")

    def test_configured_values(self) -> None:
        cfg = _parse_config_dict(make_test_config_dict(sync=_UPSTREAM_MAIN))
        assert (cfg.sync_remote, cfg.sync_branch) == ("upstream", "main")

    @pytest.mark.parametrize(
        "section",
        [{"remote": ""}, {"branch": "has space"}, {"remote": 3}, ["origin"]],
    )
    def test_invalid_values_are_refused(self, section: object) -> None:
        with pytest.raises(ConfigValidationError, match="sync"):
            _parse_config_dict(make_test_config_dict(sync=section))

    def test_hypergumbo_config_keeps_origin_and_dev(self) -> None:
        template = _REPO_ROOT / ".agent" / "tracker" / "config.yaml.template"
        cfg = _parse_config_dict(yaml.safe_load(template.read_text()))
        assert (cfg.sync_remote, cfg.sync_branch) == ("origin", "dev")


class TestSyncTarget:
    def test_reads_the_repository_config(self, tmp_path: Path) -> None:
        _write_config(tmp_path, sync=_UPSTREAM_MAIN)
        assert sync.sync_target(tmp_path) == ("upstream", "main")

    def test_no_config_file_is_the_built_in_defaults(self, tmp_path: Path) -> None:
        assert sync.sync_target(tmp_path) == ("origin", "main")

    def test_unloadable_config_counts_as_absent(self, tmp_path: Path) -> None:
        tracker = tmp_path / ".agent" / "tracker"
        tracker.mkdir(parents=True)
        (tracker / "config.yaml").write_text("statuses: [")
        assert sync.sync_target(tmp_path) == ("origin", "dev")


class TestUpstreamMainRepository:
    def test_pending_lines_count_against_the_configured_branch(
        self, upstream_repo: Path,
    ) -> None:
        """Ops committed locally but not pushed are pending against upstream/main.

        Against HEAD (what a missing ``origin/dev`` falls back to) they are not.
        """
        ops = upstream_repo / ".agent" / "tracker" / ".ops"
        ops.mkdir(parents=True)
        (ops / ".WI-a.ops").write_text("one\ntwo\nthree\n")
        _git(upstream_repo, "add", "-f", ".agent/tracker/.ops/.WI-a.ops")
        _git(upstream_repo, "commit", "-qm", "local ops")
        _git(upstream_repo, "fetch", "-q", "upstream")
        assert sync.pending_sync_lines(upstream_repo) == 3
        assert sync.pending_sync_lines(upstream_repo, "origin", "dev") == 0

    def test_preflight_uses_the_configured_remote(
        self, upstream_repo: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _git(upstream_repo, "remote", "set-url", "upstream",
             "https://github.com/someone/project.git")
        monkeypatch.setenv("HG_GITHUB_TOKEN", "t")
        ops = upstream_repo / ".agent" / "tracker" / ".ops"
        ops.mkdir(parents=True)
        (ops / ".gitkeep").write_text("")
        with patch.object(sync, "validate_all") as validate:
            validate.return_value.ok = True
            pre = sync.preflight_check(upstream_repo)
        assert pre.ok, pre.error
        assert pre.push_remote == "upstream"
        assert pre.api_base == "https://api.github.com/repos/someone/project"

    def test_preflight_names_the_missing_remote(
        self, upstream_repo: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HG_GITHUB_TOKEN", "t")
        ops = upstream_repo / ".agent" / "tracker" / ".ops"
        ops.mkdir(parents=True)
        (ops / ".gitkeep").write_text("")
        with patch.object(sync, "validate_all") as validate:
            validate.return_value.ok = True
            pre = sync.preflight_check(upstream_repo, remote="origin")
        assert not pre.ok
        assert pre.error == "no remote 'origin' configured"

    def test_preflight_unparseable_remote_url_names_it(
        self, upstream_repo: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HG_GITHUB_TOKEN", "t")
        ops = upstream_repo / ".agent" / "tracker" / ".ops"
        ops.mkdir(parents=True)
        (ops / ".gitkeep").write_text("")
        with patch.object(sync, "validate_all") as validate:
            validate.return_value.ok = True
            pre = sync.preflight_check(upstream_repo)
        assert not pre.ok
        assert "remote 'upstream'" in pre.error

    def test_do_sync_targets_the_configured_branch(self, upstream_repo: Path) -> None:
        calls: list[tuple[str, ...]] = []

        def fake_git(_root: Path, *args: str, **_kw: object) -> Any:
            calls.append(args)
            return subprocess.CompletedProcess(args, 1, "", "no")

        pre = sync.PreflightResult(
            ok=True, repo_root=upstream_repo, git_dir=upstream_repo / ".git",
            original_branch="main", changed_files=["x"], push_remote="upstream",
        )
        with patch.object(sync, "_git", side_effect=fake_git):
            result = sync.do_sync(upstream_repo, pre)
        assert not result.success
        assert calls[0] == ("fetch", "--", "upstream", "main")
        assert ("rev-parse", "upstream/main") in calls

    def test_prune_reads_the_configured_remote_and_branch(
        self, upstream_repo: Path,
    ) -> None:
        calls: list[tuple[str, ...]] = []

        def fake_git(_root: Path, *args: str, **_kw: object) -> Any:
            calls.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        with patch.object(sync, "_git", side_effect=fake_git):
            assert sync.prune_superseded_sync_branches(upstream_repo) == []
        assert calls[0] == ("fetch", "--", "upstream", "main")
        assert ("rev-parse", "upstream/main^{tree}") in calls

    def test_setup_checks_the_configured_remote(
        self, upstream_repo: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("HG_GITHUB_TOKEN", "t")
        root = upstream_repo / ".agent"
        configured = _check_sync_prerequisites(
            root, upstream_repo, make_test_config(sync_remote="upstream"),
        )
        assert "No remote" not in configured.message + "".join(configured.details)
        default = _check_sync_prerequisites(root, upstream_repo, make_test_config())
        assert "No remote 'origin' configured" in (
            default.message + "".join(default.details)
        )
