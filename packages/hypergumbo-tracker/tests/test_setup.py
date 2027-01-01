# SPDX-License-Identifier: MPL-2.0
"""Tests for hypergumbo_tracker.setup — idempotent setup wizard.

Covers the setup checks in their reachable states (ok, fixed, warn, error),
the top-level run_setup() orchestration, and CLI integration via _cmd_setup.
Check #22 (sync prerequisites) is tested in test_sync.py.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import textwrap
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from helpers import TRACKER_TEST_STATUSES, make_test_config, make_test_config_dict

from hypergumbo_tracker.cli import EXIT_SUCCESS, EXIT_USER_ERROR, main
from hypergumbo_tracker.setup import (
    MANAGED_BLOCK_BEGIN,
    MANAGED_BLOCK_CONTENT,
    MANAGED_BLOCK_END,
    TRACKER_CONCEPTS,
    _POLICY_TEMPLATE,
    _inject_managed_block,
    CheckResult,
    _check_actor_resolution,
    _check_agents_md,
    _check_autonomous_mode,
    _check_config_drift,
    _check_config_ownership,
    _check_config_permissions,
    _check_config_template,
    _check_config_validation,
    _check_config_yaml,
    _check_directory_structure,
    _check_existing_data,
    _check_git_repo,
    _check_gitattributes,
    _check_gitignore,
    _check_group_permissions,
    _check_home_traversable,
    _check_shared_repository,
    _check_hooks_path,
    _check_ops_writable,
    _check_precommit_hook,
    _check_reflection_state,
    _check_stop_hook,
    _check_textconv,
    _check_tracker_wrapper,
    _check_protected_config,
    _check_install_provenance,
    _writers_other_than,
    _sanitize_remote,
    _git_https_url,
    _head_sha,
    _human_install_lines,
    _HUMAN_HTRAC,
    _HUMAN_VENV,
    _detect_shared_group,
    authoritative_config,
    _ensure_safe_directory,
    config_lock,
    config_unlock,
    format_results,
    generate_human_shim,
    results_to_json,
    run_setup,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_agent_dir(tmp_path: Path) -> Path:
    """Create a minimal .agent/ directory (no subdirs)."""
    root = tmp_path / ".agent"
    root.mkdir()
    return root


def _make_full_agent_dir(tmp_path: Path) -> Path:
    """Create a fully populated .agent/ directory structure."""
    root = tmp_path / ".agent"
    (root / "tracker" / ".ops").mkdir(parents=True)
    (root / "tracker-workspace" / ".ops").mkdir(parents=True)
    (root / "tracker-workspace" / "stealth").mkdir(parents=True)
    return root


def _write_config_template(root: Path) -> None:
    """Write a valid config.yaml.template."""
    from helpers import make_test_config_dict

    template = root / "tracker" / "config.yaml.template"
    template.write_text(yaml.dump(make_test_config_dict()))


def _write_config(root: Path, raw: dict[str, Any] | None = None) -> None:
    """Write a config.yaml (valid by default)."""
    if raw is None:
        from helpers import make_test_config_dict

        raw = make_test_config_dict()
    (root / "tracker").mkdir(parents=True, exist_ok=True)
    (root / "tracker" / "config.yaml").write_text(yaml.dump(raw))


# ---------------------------------------------------------------------------
# _detect_shared_group helper
# ---------------------------------------------------------------------------


class TestDetectSharedGroup:
    """Tests for _detect_shared_group helper."""

    def test_primary_group_returns_none(self, tmp_path: Path) -> None:
        """Dirs owned by primary group → no shared group detected."""
        root = _make_full_agent_dir(tmp_path)
        result = _detect_shared_group(root)
        assert result is None

    def test_root_has_shared_gid(self, tmp_path: Path) -> None:
        """Root dir has a non-primary gid → returns that gid."""
        root = _make_full_agent_dir(tmp_path)
        current_gid = os.stat(root).st_gid
        fake_gid = current_gid + 1

        fake_stat = MagicMock()
        fake_stat.st_gid = fake_gid

        with (
            patch.object(Path, "stat", return_value=fake_stat),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(pw_gid=current_gid),
            ),
        ):
            result = _detect_shared_group(root)
        assert result == fake_gid

    def test_parent_has_shared_gid_when_root_absent(self, tmp_path: Path) -> None:
        """Root doesn't exist, parent has shared gid → returns parent gid."""
        root = tmp_path / "nonexistent" / ".agent"
        parent = root.parent
        parent.mkdir(parents=True)
        current_gid = os.stat(parent).st_gid
        fake_gid = current_gid + 1

        original_stat = Path.stat
        original_exists = Path.exists

        def mock_stat(self, *a, **kw):
            if self == parent:
                m = MagicMock()
                m.st_gid = fake_gid
                return m
            return original_stat(self, *a, **kw)

        def mock_exists(self, *a, **kw):
            if self == root:
                return False
            return original_exists(self, *a, **kw)

        with (
            patch.object(Path, "stat", mock_stat),
            patch.object(Path, "exists", mock_exists),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(pw_gid=current_gid),
            ),
        ):
            result = _detect_shared_group(root)
        assert result == fake_gid

    def test_neither_exists_returns_none(self, tmp_path: Path) -> None:
        """Neither root nor parent exists → None."""
        root = tmp_path / "nonexistent" / "also_nonexistent" / ".agent"
        with patch(
            "hypergumbo_tracker.setup.pwd.getpwuid",
            return_value=MagicMock(pw_gid=os.stat(tmp_path).st_gid),
        ):
            result = _detect_shared_group(root)
        assert result is None


# ---------------------------------------------------------------------------
# Check #1: Git repo
# ---------------------------------------------------------------------------


class TestCheckGitRepo:
    """Tests for _check_git_repo (check #1)."""

    def test_no_git_repo(self, tmp_path: Path) -> None:
        root = tmp_path / ".agent"
        root.mkdir()
        result, repo_root = _check_git_repo(root)
        assert result.status == "warn"
        assert result.name == "git_repo"
        assert repo_root is None
        assert "not inside" in result.message.lower()

    def test_git_repo_found(self, tmp_path: Path) -> None:
        # Create a .git directory
        (tmp_path / ".git").mkdir()
        root = tmp_path / ".agent"
        root.mkdir()
        result, repo_root = _check_git_repo(root)
        assert result.status == "ok"
        assert repo_root == tmp_path

    def test_git_worktree(self, tmp_path: Path) -> None:
        # Simulate worktree: .git is a file
        (tmp_path / ".git").write_text("gitdir: /some/other/path")
        root = tmp_path / ".agent"
        root.mkdir()
        result, repo_root = _check_git_repo(root)
        assert result.status == "ok"
        assert repo_root == tmp_path


# ---------------------------------------------------------------------------
# Check #2: Directory structure
# ---------------------------------------------------------------------------


class TestCheckDirectoryStructure:
    """Tests for _check_directory_structure (check #2)."""

    def test_creates_all_dirs(self, tmp_path: Path) -> None:
        root = tmp_path / ".agent"
        # Don't create root yet — let the check do it
        result = _check_directory_structure(root)
        assert result.status == "fixed"
        assert result.name == "directory_structure"
        assert (root / "tracker" / ".ops").is_dir()
        assert (root / "tracker-workspace" / ".ops").is_dir()
        assert (root / "tracker-workspace" / "stealth").is_dir()

    def test_all_exist(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_directory_structure(root)
        assert result.status == "ok"

    def test_partial_dirs(self, tmp_path: Path) -> None:
        root = tmp_path / ".agent"
        (root / "tracker").mkdir(parents=True)
        # Missing .ops, workspace, etc.
        result = _check_directory_structure(root)
        assert result.status == "fixed"
        assert "Created" in result.message

    def test_shared_group_applied_on_create(self, tmp_path: Path) -> None:
        """When _detect_shared_group returns a gid, newly created dirs get it."""
        root = tmp_path / ".agent"
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch("hypergumbo_tracker.setup.os.chown") as mock_chown,
            patch("hypergumbo_tracker.setup.os.chmod") as mock_chmod,
        ):
            result = _check_directory_structure(root)
        assert result.status == "fixed"
        # chown and chmod called for each newly created dir
        assert mock_chown.call_count > 0
        assert mock_chmod.call_count > 0
        # Check that setgid + group-write mode was used
        for call in mock_chmod.call_args_list:
            assert call[0][1] == 0o2775

    def test_no_shared_group_no_chown(self, tmp_path: Path) -> None:
        """No shared group → no chown/chmod calls."""
        root = tmp_path / ".agent"
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=None
            ),
            patch("hypergumbo_tracker.setup.os.chown") as mock_chown,
            patch("hypergumbo_tracker.setup.os.chmod") as mock_chmod,
        ):
            result = _check_directory_structure(root)
        assert result.status == "fixed"
        mock_chown.assert_not_called()
        mock_chmod.assert_not_called()

    def test_chown_failure_silent(self, tmp_path: Path) -> None:
        """OSError on chown is silently ignored."""
        root = tmp_path / ".agent"
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "hypergumbo_tracker.setup.os.chown",
                side_effect=OSError("permission denied"),
            ),
        ):
            result = _check_directory_structure(root)
        # Still reports fixed (directories were created)
        assert result.status == "fixed"

    def test_existing_dirs_not_modified(self, tmp_path: Path) -> None:
        """Existing directories are not chown/chmod'd."""
        root = _make_full_agent_dir(tmp_path)
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch("hypergumbo_tracker.setup.os.chown") as mock_chown,
            patch("hypergumbo_tracker.setup.os.chmod") as mock_chmod,
        ):
            result = _check_directory_structure(root)
        assert result.status == "ok"
        mock_chown.assert_not_called()
        mock_chmod.assert_not_called()


# ---------------------------------------------------------------------------
# Check #3: .gitattributes
# ---------------------------------------------------------------------------


class TestCheckGitattributes:
    """Tests for _check_gitattributes (check #3)."""

    def test_creates_missing(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_gitattributes(root)
        assert result.status == "fixed"
        content = (root / "tracker" / ".ops" / ".gitattributes").read_text()
        assert "*.ops merge=union" in content

    def test_already_present(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        for ops_dir in [
            root / "tracker" / ".ops",
            root / "tracker-workspace" / ".ops",
        ]:
            (ops_dir / ".gitattributes").write_text("*.ops merge=union\n")
        result = _check_gitattributes(root)
        assert result.status == "ok"

    def test_appends_to_existing(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        ga = root / "tracker" / ".ops" / ".gitattributes"
        ga.write_text("# some existing content")
        # Workspace one is fine
        (root / "tracker-workspace" / ".ops" / ".gitattributes").write_text(
            "*.ops merge=union\n"
        )
        result = _check_gitattributes(root)
        assert result.status == "fixed"
        content = ga.read_text()
        assert "# some existing content" in content
        assert "*.ops merge=union" in content

    def test_appends_with_trailing_newline(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        ga = root / "tracker" / ".ops" / ".gitattributes"
        ga.write_text("# existing\n")
        (root / "tracker-workspace" / ".ops" / ".gitattributes").write_text(
            "*.ops merge=union\n"
        )
        result = _check_gitattributes(root)
        assert result.status == "fixed"
        content = ga.read_text()
        # Should not have double newlines
        assert "# existing\n*.ops merge=union\n" == content


# ---------------------------------------------------------------------------
# Check #4: .gitignore
# ---------------------------------------------------------------------------


class TestCheckGitignore:
    """Tests for _check_gitignore (check #4)."""

    def test_creates_missing(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_gitignore(root)
        assert result.status == "fixed"
        assert "config.yaml" in (root / "tracker" / ".gitignore").read_text()
        assert "*.ops" in (
            root / "tracker-workspace" / "stealth" / ".gitignore"
        ).read_text()

    def test_already_present(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        (root / "tracker" / ".gitignore").write_text("config.yaml\n")
        (root / "tracker-workspace" / "stealth" / ".gitignore").write_text("*.ops\n")
        result = _check_gitignore(root)
        assert result.status == "ok"

    def test_appends_missing_line(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        gi = root / "tracker" / ".gitignore"
        gi.write_text("other-stuff")
        (root / "tracker-workspace" / "stealth" / ".gitignore").write_text("*.ops\n")
        result = _check_gitignore(root)
        assert result.status == "fixed"
        content = gi.read_text()
        assert "other-stuff" in content
        assert "config.yaml" in content

    def test_root_gitignore_created(self, tmp_path: Path) -> None:
        """Root .gitignore entries for tracker ephemeral files are added."""
        root = _make_full_agent_dir(tmp_path)
        (root / "tracker" / ".gitignore").write_text("config.yaml\n")
        (root / "tracker-workspace" / "stealth" / ".gitignore").write_text("*.ops\n")
        result = _check_gitignore(root, repo_root=tmp_path)
        assert result.status == "fixed"
        content = (tmp_path / ".gitignore").read_text()
        assert ".agent/.cache-*.db" in content
        assert ".agent/.sync-logs/" in content
        assert ".ci/pytest-output.log" in content

    def test_root_gitignore_already_present(self, tmp_path: Path) -> None:
        """Root .gitignore with all entries returns ok."""
        root = _make_full_agent_dir(tmp_path)
        (root / "tracker" / ".gitignore").write_text("config.yaml\n")
        (root / "tracker-workspace" / "stealth" / ".gitignore").write_text("*.ops\n")
        root_gi = tmp_path / ".gitignore"
        root_gi.write_text(
            ".agent/.cache-*.db\n.agent/.sync-logs/\n.ci/pytest-output.log\n"
        )
        result = _check_gitignore(root, repo_root=tmp_path)
        assert result.status == "ok"

    def test_root_gitignore_no_trailing_newline(self, tmp_path: Path) -> None:
        """Root .gitignore without trailing newline gets one before append."""
        root = _make_full_agent_dir(tmp_path)
        (root / "tracker" / ".gitignore").write_text("config.yaml\n")
        (root / "tracker-workspace" / "stealth" / ".gitignore").write_text("*.ops\n")
        root_gi = tmp_path / ".gitignore"
        root_gi.write_text("existing-entry")
        result = _check_gitignore(root, repo_root=tmp_path)
        assert result.status == "fixed"
        content = root_gi.read_text()
        assert "existing-entry\n" in content


# ---------------------------------------------------------------------------
# Check #5: config.yaml.template
# ---------------------------------------------------------------------------


class TestCheckConfigTemplate:
    """Tests for _check_config_template (check #5)."""

    def test_exists(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config_template(root)
        result = _check_config_template(root)
        assert result.status == "ok"

    def test_missing_creates_from_defaults(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_config_template(root)
        assert result.status == "fixed"
        assert "created" in result.message
        template = root / "tracker" / "config.yaml.template"
        assert template.exists()
        content = template.read_text()
        assert "kinds" in content
        assert "statuses" in content

    def test_idempotent(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result1 = _check_config_template(root)
        assert result1.status == "fixed"
        result2 = _check_config_template(root)
        assert result2.status == "ok"


# ---------------------------------------------------------------------------
# Check #6: config.yaml
# ---------------------------------------------------------------------------


class TestCheckConfigYaml:
    """Tests for _check_config_yaml (check #6)."""

    def test_exists_valid(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(root)
        result = _check_config_yaml(root)
        assert result.status == "ok"

    def test_missing_with_template(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config_template(root)
        result = _check_config_yaml(root)
        assert result.status == "fixed"
        assert "copied from template" in result.message
        assert (root / "tracker" / "config.yaml").exists()

    def test_missing_no_template(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_config_yaml(root)
        assert result.status == "warn"
        assert "not found" in result.message

    def test_unparseable_with_template(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config_template(root)
        (root / "tracker" / "config.yaml").write_text("{{invalid yaml!!")
        result = _check_config_yaml(root)
        assert result.status == "fixed"
        assert ".old" in result.message
        assert (root / "tracker" / "config.yaml.old").exists()
        # New config should be from template
        assert (root / "tracker" / "config.yaml").exists()

    def test_unparseable_no_template(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        (root / "tracker" / "config.yaml").write_text("{{invalid yaml!!")
        result = _check_config_yaml(root)
        assert result.status == "warn"
        assert ".old" in result.message
        assert (root / "tracker" / "config.yaml.old").exists()

    def test_empty_file(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config_template(root)
        (root / "tracker" / "config.yaml").write_text("")
        result = _check_config_yaml(root)
        assert result.status == "fixed"
        assert ".old" in result.message

    def test_non_dict_yaml(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config_template(root)
        (root / "tracker" / "config.yaml").write_text("- a list\n- not a mapping\n")
        result = _check_config_yaml(root)
        assert result.status == "fixed"
        assert ".old" in result.message


# ---------------------------------------------------------------------------
# Check #7: Config validation
# ---------------------------------------------------------------------------


class TestCheckConfigValidation:
    """Tests for _check_config_validation (check #7)."""

    def test_no_config(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_config_validation(root)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_valid_config(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(root)
        result = _check_config_validation(root)
        assert result.status == "ok"

    def test_invalid_config(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(root, {"statuses": []})  # Invalid: empty statuses
        result = _check_config_validation(root)
        assert result.status == "error"
        assert "failed" in result.message.lower()

    def test_non_dict_config(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        (root / "tracker" / "config.yaml").write_text("42\n")
        result = _check_config_validation(root)
        assert result.status == "error"
        assert "not a YAML mapping" in result.message

    def test_yaml_error(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        (root / "tracker" / "config.yaml").write_text("{{broken yaml")
        result = _check_config_validation(root)
        assert result.status == "error"
        assert "YAML parse error" in result.message

    def test_former_key_name_is_reported_as_renamed(self, tmp_path: Path) -> None:
        """A config that spells person_only_statuses by its former name is
        valid (the key is read) and reported, so the file can be moved to
        the current name (ADR-0067)."""
        from helpers import make_test_config_dict

        raw = make_test_config_dict()
        raw["stop_hook"]["human_only_statuses"] = raw["stop_hook"].pop(
            "person_only_statuses",
        )
        root = _make_full_agent_dir(tmp_path)
        _write_config(root, raw)
        result = _check_config_validation(root)
        assert result.status == "warn"
        assert result.message == (
            "Config validation passed; renamed: "
            "stop_hook.human_only_statuses is now stop_hook.person_only_statuses"
        )
        assert "htrac setup configure" in result.details[-1]


# ---------------------------------------------------------------------------
# Check #8: Config drift
# ---------------------------------------------------------------------------


class TestCheckConfigDrift:
    """Tests for _check_config_drift (check #8)."""

    def test_no_config(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_config_drift(root)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_no_template(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(root)
        result = _check_config_drift(root)
        assert result.status == "ok"

    def test_matching(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(root)
        _write_config_template(root)
        result = _check_config_drift(root)
        assert result.status == "ok"
        assert "matches" in result.message

    def test_drift_detected(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(
            root,
            {
                "kinds": {
                    "invariant": {"prefix": "INV"},
                    "custom_kind": {"prefix": "CK"},
                },
                "statuses": ["todo_hard", "done"],
                "stop_hook": {
                    "blocking_statuses": ["todo_hard"],
                    "resolved_statuses": ["done"],
                },
                "lamport_branches": ["dev"],
            },
        )
        _write_config_template(root)
        result = _check_config_drift(root)
        assert result.status == "warn"
        assert "drift" in result.message.lower()

    def test_yaml_error_skipped(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        (root / "tracker" / "config.yaml").write_text("{{bad yaml")
        _write_config_template(root)
        result = _check_config_drift(root)
        assert result.status == "ok"
        assert "skipped" in result.message


# ---------------------------------------------------------------------------
# Check #9: Actor resolution
# ---------------------------------------------------------------------------


class TestCheckActorResolution:
    """Tests for _check_actor_resolution (check #9)."""

    def test_human_user(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(root)
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ):
            result = _check_actor_resolution(root)
        assert result.status == "ok"
        assert "alice" in result.message

    def test_agent_user(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(root)
        with patch(
            "hypergumbo_tracker.setup.resolve_actor",
            return_value=("agent", "bot_agent"),
        ):
            result = _check_actor_resolution(root)
        assert result.status == "warn"
        assert "bot_agent" in result.message

    def test_no_config(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ):
            result = _check_actor_resolution(root)
        assert result.status == "ok"

    def test_yaml_error_fallback(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        (root / "tracker" / "config.yaml").write_text("{{bad yaml")
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ):
            result = _check_actor_resolution(root)
        assert result.status == "ok"

    def test_custom_patterns(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(
            root,
            {
                "kinds": {"work_item": {"prefix": "WI"}},
                "statuses": ["todo_hard", "done"],
                "stop_hook": {
                    "blocking_statuses": ["todo_hard"],
                    "resolved_statuses": ["done"],
                },
                "actor_resolution": {"agent_usernames": ["ci_*"]},
                "lamport_branches": ["dev"],
            },
        )
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ) as mock_resolve:
            result = _check_actor_resolution(root)
            mock_resolve.assert_called_once_with(["ci_*"])
        assert result.status == "ok"

    def test_non_list_agent_usernames_fallback(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(
            root,
            {
                "kinds": {"work_item": {"prefix": "WI"}},
                "statuses": ["todo_hard", "done"],
                "stop_hook": {
                    "blocking_statuses": ["todo_hard"],
                    "resolved_statuses": ["done"],
                },
                "actor_resolution": {"agent_usernames": "not-a-list"},
                "lamport_branches": ["dev"],
            },
        )
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ) as mock_resolve:
            result = _check_actor_resolution(root)
            # Falls back to default patterns
            mock_resolve.assert_called_once_with(["*_agent"])

    def test_non_dict_actor_resolution(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(
            root,
            {
                "kinds": {"work_item": {"prefix": "WI"}},
                "statuses": ["todo_hard", "done"],
                "stop_hook": {
                    "blocking_statuses": ["todo_hard"],
                    "resolved_statuses": ["done"],
                },
                "actor_resolution": "not-a-dict",
                "lamport_branches": ["dev"],
            },
        )
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ) as mock_resolve:
            result = _check_actor_resolution(root)
            # Falls back to default patterns
            mock_resolve.assert_called_once_with(["*_agent"])

    def test_empty_agent_usernames_fallback(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(
            root,
            {
                "kinds": {"work_item": {"prefix": "WI"}},
                "statuses": ["todo_hard", "done"],
                "stop_hook": {
                    "blocking_statuses": ["todo_hard"],
                    "resolved_statuses": ["done"],
                },
                "actor_resolution": {"agent_usernames": []},
                "lamport_branches": ["dev"],
            },
        )
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ) as mock_resolve:
            result = _check_actor_resolution(root)
            mock_resolve.assert_called_once_with(["*_agent"])


# ---------------------------------------------------------------------------
# Check #10: Config ownership
# ---------------------------------------------------------------------------


class TestCheckConfigOwnership:
    """Tests for _check_config_ownership (check #10)."""

    def test_no_config(self, tmp_path: Path) -> None:
        root = tmp_path / ".agent"
        root.mkdir()
        result = _check_config_ownership(root)
        assert result.status == "ok"
        assert "skipped" in result.message

    def _make_with_config(self, tmp_path: Path) -> Path:
        """Helper: create .agent dir with config.yaml files."""
        root = _make_full_agent_dir(tmp_path)
        (root / "tracker" / "config.yaml").write_text("statuses: []")
        (root / "tracker-workspace" / "config.yaml").write_text("statuses: []")
        return root

    def test_owned_by_human(self, tmp_path: Path) -> None:
        root = self._make_with_config(tmp_path)
        with patch(
            "hypergumbo_tracker.setup.resolve_actor",
            return_value=("human", "jgstern"),
        ):
            result = _check_config_ownership(root)
        assert result.status == "ok"

    def test_agent_owns_config_warns(self, tmp_path: Path) -> None:
        root = self._make_with_config(tmp_path)
        with patch(
            "hypergumbo_tracker.setup.resolve_actor",
            return_value=("agent", "myproject_agent"),
        ):
            result = _check_config_ownership(root)
        # Agent owns the file (same uid), so it should warn
        assert result.status == "warn"
        assert "agent" in result.message

    def test_agent_different_owner_ok(self, tmp_path: Path) -> None:
        root = self._make_with_config(tmp_path)
        config = root / "tracker" / "config.yaml"
        # Simulate config owned by a different uid (human)
        real_stat = config.stat()
        fake_stat = MagicMock()
        fake_stat.st_uid = real_stat.st_uid + 1  # Different from current uid
        with (
            # Path.stat is patched for every path below; the patterns do not
            # matter once resolve_actor is patched, so keep their lookup off it.
            patch(
                "hypergumbo_tracker.setup.agent_patterns_for",
                return_value=["*_agent"],
            ),
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("agent", "myproject_agent"),
            ),
            patch.object(Path, "stat", return_value=fake_stat),
        ):
            result = _check_config_ownership(root)
        assert result.status == "ok"

    def test_human_fixes_wrong_owner(self, tmp_path: Path) -> None:
        root = self._make_with_config(tmp_path)
        config = root / "tracker" / "config.yaml"
        real_stat = config.stat()
        fake_stat = MagicMock()
        fake_stat.st_uid = real_stat.st_uid + 1  # Different from current uid
        with (
            # Path.stat is patched for every path below; the patterns do not
            # matter once resolve_actor is patched, so keep their lookup off it.
            patch(
                "hypergumbo_tracker.setup.agent_patterns_for",
                return_value=["*_agent"],
            ),
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "jgstern"),
            ),
            patch.object(Path, "stat", return_value=fake_stat),
            patch("hypergumbo_tracker.setup.os.chown") as mock_chown,
        ):
            result = _check_config_ownership(root)
        assert result.status == "fixed"
        assert mock_chown.called

    def test_invalid_yaml_config(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        (root / "tracker" / "config.yaml").write_text(": bad yaml {{{")
        (root / "tracker-workspace" / "config.yaml").write_text("statuses: []")
        with patch(
            "hypergumbo_tracker.setup.resolve_actor",
            return_value=("agent", "myproject_agent"),
        ):
            result = _check_config_ownership(root)
        # Should still work with default patterns
        assert result.status == "warn"

    def test_human_chown_fails_copy_delete_succeeds(self, tmp_path: Path) -> None:
        """chown fails but copy-delete-rename fallback succeeds."""
        root = _make_full_agent_dir(tmp_path)
        config = root / "tracker" / "config.yaml"
        config.write_text("statuses: []")
        real_uid = os.getuid()
        fake_uid = real_uid + 1

        original_stat = Path.stat

        def stat_wrong_owner(self, *a, **kw):
            st = original_stat(self, *a, **kw)
            if self.name == "config.yaml":
                mock_st = MagicMock()
                mock_st.st_uid = fake_uid
                return mock_st
            return st

        with (
            # Path.stat is patched for every path below; the patterns do not
            # matter once resolve_actor is patched, so keep their lookup off it.
            patch(
                "hypergumbo_tracker.setup.agent_patterns_for",
                return_value=["*_agent"],
            ),
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "jgstern"),
            ),
            patch.object(Path, "stat", stat_wrong_owner),
            patch(
                "hypergumbo_tracker.setup.os.chown",
                side_effect=OSError("permission denied"),
            ),
        ):
            result = _check_config_ownership(root)
        assert result.status == "fixed"
        assert config.exists()

    def test_human_chown_fails_unlink_fails(self, tmp_path: Path) -> None:
        """chown fails, copy succeeds but unlink fails (sticky bit) → sudo advisory."""
        root = self._make_with_config(tmp_path)
        config = root / "tracker" / "config.yaml"
        real_stat = config.stat()
        fake_stat = MagicMock()
        fake_stat.st_uid = real_stat.st_uid + 1
        with (
            # Path.stat is patched for every path below; the patterns do not
            # matter once resolve_actor is patched, so keep their lookup off it.
            patch(
                "hypergumbo_tracker.setup.agent_patterns_for",
                return_value=["*_agent"],
            ),
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "jgstern"),
            ),
            patch.object(Path, "stat", return_value=fake_stat),
            patch(
                "hypergumbo_tracker.setup.os.chown",
                side_effect=OSError("permission denied"),
            ),
            patch(
                "hypergumbo_tracker.setup.shutil.copy2",
            ),
            patch.object(
                Path,
                "unlink",
                side_effect=OSError("sticky bit"),
            ),
        ):
            result = _check_config_ownership(root)
        assert result.status == "warn"
        assert "sudo" in result.details[1]

    def test_human_chown_fails_copy_fails(self, tmp_path: Path) -> None:
        """chown fails and copy also fails → sudo advisory."""
        root = self._make_with_config(tmp_path)
        config = root / "tracker" / "config.yaml"
        real_stat = config.stat()
        fake_stat = MagicMock()
        fake_stat.st_uid = real_stat.st_uid + 1
        with (
            # Path.stat is patched for every path below; the patterns do not
            # matter once resolve_actor is patched, so keep their lookup off it.
            patch(
                "hypergumbo_tracker.setup.agent_patterns_for",
                return_value=["*_agent"],
            ),
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "jgstern"),
            ),
            patch.object(Path, "stat", return_value=fake_stat),
            patch(
                "hypergumbo_tracker.setup.os.chown",
                side_effect=OSError("permission denied"),
            ),
            patch(
                "hypergumbo_tracker.setup.shutil.copy2",
                side_effect=OSError("cannot copy"),
            ),
        ):
            result = _check_config_ownership(root)
        assert result.status == "warn"
        assert "sudo" in result.details[1]


# ---------------------------------------------------------------------------
# Check #10b: Config permissions (0444)
# ---------------------------------------------------------------------------


class TestCheckConfigPermissions:
    """Tests for _check_config_permissions (check #10b)."""

    def test_no_config(self, tmp_path: Path) -> None:
        root = tmp_path / ".agent"
        root.mkdir()
        result = _check_config_permissions(root)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_already_0444(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        config = root / "tracker" / "config.yaml"
        config.write_text("statuses: []")
        config.chmod(0o444)
        result = _check_config_permissions(root)
        assert result.status == "ok"
        assert "read-only" in result.message

    def test_human_fixes_permissions(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        config = root / "tracker" / "config.yaml"
        config.write_text("statuses: []")
        config.chmod(0o644)
        with patch(
            "hypergumbo_tracker.setup.resolve_actor",
            return_value=("human", "jgstern"),
        ):
            result = _check_config_permissions(root)
        assert result.status == "fixed"
        assert config.stat().st_mode & 0o777 == 0o444

    def test_agent_warns(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        config = root / "tracker" / "config.yaml"
        config.write_text("statuses: []")
        config.chmod(0o644)
        with patch(
            "hypergumbo_tracker.setup.resolve_actor",
            return_value=("agent", "test_agent"),
        ):
            result = _check_config_permissions(root)
        assert result.status == "warn"
        assert "chmod 444" in "\n".join(result.details)

    def test_invalid_yaml_config(self, tmp_path: Path) -> None:
        """Invalid YAML still gets checked for permissions."""
        root = _make_full_agent_dir(tmp_path)
        config = root / "tracker" / "config.yaml"
        config.write_text(": bad yaml {{{")
        config.chmod(0o644)
        with patch(
            "hypergumbo_tracker.setup.resolve_actor",
            return_value=("human", "jgstern"),
        ):
            result = _check_config_permissions(root)
        assert result.status == "fixed"

    def test_workspace_config_included(self, tmp_path: Path) -> None:
        """Both tracker and workspace config.yaml are checked."""
        root = _make_full_agent_dir(tmp_path)
        config1 = root / "tracker" / "config.yaml"
        config2 = root / "tracker-workspace" / "config.yaml"
        config1.write_text("statuses: []")
        config2.write_text("statuses: []")
        config1.chmod(0o644)
        config2.chmod(0o644)
        with patch(
            "hypergumbo_tracker.setup.resolve_actor",
            return_value=("human", "jgstern"),
        ):
            result = _check_config_permissions(root)
        assert result.status == "fixed"
        assert config1.stat().st_mode & 0o777 == 0o444
        assert config2.stat().st_mode & 0o777 == 0o444


# ---------------------------------------------------------------------------
# config_lock / config_unlock helpers
# ---------------------------------------------------------------------------


class TestConfigLockUnlock:
    """Tests for config_lock and config_unlock helpers."""

    @pytest.fixture(autouse=True)
    def _as_human(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """These cases exercise the LEGITIMATE direction of the chmod fallback.

        The fallback refuses to run for an agent, because it rewrites the
        file and hands ownership to the caller (history: INV-mizid). The suite runs as
        the agent account, so without this the fallback cases below would assert
        against the refusal instead of against the behaviour they cover. The
        refusal itself is tested in test_protected_config.py.
        """
        monkeypatch.setattr(
            "hypergumbo_tracker.setup.resolve_actor",
            lambda *a, **k: ("human", "alice"),
        )

    def test_lock_sets_0444(self, tmp_path: Path) -> None:
        f = tmp_path / "config.yaml"
        f.write_text("data")
        f.chmod(0o644)
        config_lock(f)
        assert f.stat().st_mode & 0o777 == 0o444

    def test_unlock_sets_0644(self, tmp_path: Path) -> None:
        f = tmp_path / "config.yaml"
        f.write_text("data")
        f.chmod(0o444)
        config_unlock(f)
        assert f.stat().st_mode & 0o777 == 0o644

    def test_lock_nonexistent_noop(self, tmp_path: Path) -> None:
        f = tmp_path / "nonexistent.yaml"
        config_lock(f)  # Should not raise

    def test_unlock_nonexistent_noop(self, tmp_path: Path) -> None:
        f = tmp_path / "nonexistent.yaml"
        config_unlock(f)  # Should not raise

    def test_lock_fallback_on_oserror(self, tmp_path: Path) -> None:
        f = tmp_path / "config.yaml"
        f.write_text("data")
        f.chmod(0o644)
        call_count = 0
        original_chmod = Path.chmod

        def chmod_side_effect(self_path: Path, mode: int) -> None:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise OSError("cross-user chmod")
            original_chmod(self_path, mode)

        with patch.object(Path, "chmod", chmod_side_effect):
            config_lock(f)
        assert f.stat().st_mode & 0o777 == 0o444
        assert f.read_text() == "data"

    def test_fallback_cleans_tmp_on_error(self, tmp_path: Path) -> None:
        """If the fallback itself fails, the sibling tempfile is cleaned up."""
        f = tmp_path / "config.yaml"
        f.write_text("data")
        f.chmod(0o644)

        def chmod_always_fail(self_path: Path, mode: int) -> None:
            raise OSError("always fail")

        with patch.object(Path, "chmod", chmod_always_fail):
            with pytest.raises(OSError, match="always fail"):
                config_lock(f)
        # No stale sibling tempfile left behind in the target's parent dir.
        leftover = list(tmp_path.glob(".htrac_config_*.yaml"))
        assert leftover == [], f"Tempfile not cleaned up: {leftover}"

    def test_fallback_uses_same_directory_tmp(self, tmp_path: Path) -> None:
        """The fallback must create its tempfile in path.parent, not /tmp.

        Load-bearing invariant: same-directory ensures os.rename is a
        single-syscall atomic replace rather than a cross-filesystem
        copy+delete (which exposes a window where readers of config.yaml
        hit EACCES/ENOENT). Mirrors the analogous invariant enforced by
        `TestTakeOwnershipFallback::test_take_ownership_uses_same_directory_tmp`
        in tests/test_store.py (history: INV-rikis).
        """
        import tempfile as real_tempfile

        f = tmp_path / "config.yaml"
        f.write_text("data")
        f.chmod(0o644)

        observed_dirs: list[Any] = []
        real_mkstemp = real_tempfile.mkstemp
        def spying_mkstemp(*args: Any, **kwargs: Any) -> Any:
            observed_dirs.append(kwargs.get("dir"))
            return real_mkstemp(*args, **kwargs)

        # Force the fallback path by making the initial chmod fail once.
        call_count = 0
        original_chmod = Path.chmod
        def chmod_once(self_path: Path, mode: int) -> None:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise OSError("cross-user chmod")
            original_chmod(self_path, mode)

        with patch.object(Path, "chmod", chmod_once):
            with patch("tempfile.mkstemp", side_effect=spying_mkstemp):
                config_lock(f)

        assert observed_dirs == [str(tmp_path)], (
            f"mkstemp was called with dir={observed_dirs}, expected "
            f"[{str(tmp_path)!r}]. /tmp-based tempfiles break the atomic "
            f"rename invariant and re-expose the config.yaml reader race."
        )

    def test_unlock_fallback_on_oserror(self, tmp_path: Path) -> None:
        f = tmp_path / "config.yaml"
        f.write_text("data")
        f.chmod(0o444)
        call_count = 0
        original_chmod = Path.chmod

        def chmod_side_effect(self_path: Path, mode: int) -> None:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise OSError("cross-user chmod")
            original_chmod(self_path, mode)

        with patch.object(Path, "chmod", chmod_side_effect):
            config_unlock(f)
        assert f.stat().st_mode & 0o777 == 0o644
        assert f.read_text() == "data"


# ---------------------------------------------------------------------------
# Check #11: Home traversable
# ---------------------------------------------------------------------------


class TestCheckHomeTraversable:
    """Tests for _check_home_traversable (check #11)."""

    def test_no_repo(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_home_traversable(root, repo_root=None)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_single_user_skip(self, tmp_path: Path) -> None:
        """No shared group → skip."""
        root = _make_full_agent_dir(tmp_path)
        with patch(
            "hypergumbo_tracker.setup._detect_shared_group", return_value=None
        ):
            result = _check_home_traversable(root, repo_root=tmp_path)
        assert result.status == "ok"
        assert "single-user" in result.message.lower()

    def test_repo_not_under_home(self, tmp_path: Path) -> None:
        """Repo is outside home dir → ok."""
        root = _make_full_agent_dir(tmp_path)
        fake_home = Path("/some/other/home")
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch("hypergumbo_tracker.setup.Path.home", return_value=fake_home),
        ):
            result = _check_home_traversable(root, repo_root=tmp_path)
        assert result.status == "ok"
        assert "not under home" in result.message.lower()

    def test_world_traversable_ok(self, tmp_path: Path) -> None:
        """Home with o+x is world-traversable."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        fake_home_stat = MagicMock()
        fake_home_stat.st_mode = stat.S_IRWXU | stat.S_IXOTH
        fake_home_stat.st_gid = 1000

        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "hypergumbo_tracker.setup.Path.home",
                return_value=tmp_path,
            ),
            patch.object(Path, "stat", return_value=fake_home_stat),
        ):
            result = _check_home_traversable(root, repo_root=tmp_path / "repo")
        assert result.status == "ok"
        assert "world-traversable" in result.message

    def test_group_traversable_ok(self, tmp_path: Path) -> None:
        """Home with g+x and matching group → ok."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        shared_gid = 9999
        fake_home_stat = MagicMock()
        fake_home_stat.st_mode = stat.S_IRWXU | stat.S_IXGRP
        fake_home_stat.st_gid = shared_gid

        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group",
                return_value=shared_gid,
            ),
            patch(
                "hypergumbo_tracker.setup.Path.home",
                return_value=tmp_path,
            ),
            patch.object(Path, "stat", return_value=fake_home_stat),
        ):
            result = _check_home_traversable(root, repo_root=tmp_path / "repo")
        assert result.status == "ok"
        assert "group-traversable" in result.message

    def test_not_traversable_warns(self, tmp_path: Path) -> None:
        """Home is mode 700 → warns with fix command."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        fake_home_stat = MagicMock()
        fake_home_stat.st_mode = stat.S_IRWXU  # 700 — no group or other access
        fake_home_stat.st_gid = 1000

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"

        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "hypergumbo_tracker.setup.Path.home",
                return_value=tmp_path,
            ),
            patch.object(Path, "stat", return_value=fake_home_stat),
            patch(
                "hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp
            ),
        ):
            result = _check_home_traversable(root, repo_root=tmp_path / "repo")
        assert result.status == "warn"
        assert "project-dev" in result.message
        assert f"sudo chmod o+x {tmp_path}" in str(result.details)

    def test_wrong_group_with_gx_still_warns(self, tmp_path: Path) -> None:
        """Home has g+x but group doesn't match shared group → warns."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        fake_home_stat = MagicMock()
        fake_home_stat.st_mode = stat.S_IRWXU | stat.S_IXGRP  # g+x but wrong group
        fake_home_stat.st_gid = 1000  # Different from shared group 9999

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"

        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "hypergumbo_tracker.setup.Path.home",
                return_value=tmp_path,
            ),
            patch.object(Path, "stat", return_value=fake_home_stat),
            patch(
                "hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp
            ),
        ):
            result = _check_home_traversable(root, repo_root=tmp_path / "repo")
        assert result.status == "warn"

    def test_path_resolution_fails(self, tmp_path: Path) -> None:
        """OSError on path resolution → skipped."""
        root = _make_full_agent_dir(tmp_path)
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch.object(Path, "resolve", side_effect=OSError("broken")),
        ):
            result = _check_home_traversable(root, repo_root=tmp_path)
        assert result.status == "ok"
        assert "resolution failed" in result.message

    def test_stat_home_fails(self, tmp_path: Path) -> None:
        """OSError on stat(home) → skipped."""
        import stat as stat_mod

        root = _make_full_agent_dir(tmp_path)

        original_stat = Path.stat

        def stat_fails_on_home(self, *a, **kw):
            if self == tmp_path:
                raise OSError("cannot stat")
            return original_stat(self, *a, **kw)

        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "hypergumbo_tracker.setup.Path.home",
                return_value=tmp_path,
            ),
            patch.object(Path, "stat", stat_fails_on_home),
        ):
            result = _check_home_traversable(root, repo_root=tmp_path / "repo")
        assert result.status == "ok"
        assert "cannot stat" in result.message

    def test_unknown_group_in_warning(self, tmp_path: Path) -> None:
        """Unknown gid in warning shows gid number instead of name."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        fake_home_stat = MagicMock()
        fake_home_stat.st_mode = stat.S_IRWXU  # 700
        fake_home_stat.st_gid = 1000

        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "hypergumbo_tracker.setup.Path.home",
                return_value=tmp_path,
            ),
            patch.object(Path, "stat", return_value=fake_home_stat),
            patch(
                "hypergumbo_tracker.setup.grp.getgrgid",
                side_effect=KeyError("unknown gid"),
            ),
        ):
            result = _check_home_traversable(root, repo_root=tmp_path / "repo")
        assert result.status == "warn"
        assert "gid 9999" in result.message


# ---------------------------------------------------------------------------
# Check #12: Group permissions
# ---------------------------------------------------------------------------


class TestCheckGroupPermissions:
    """Tests for _check_group_permissions (check #12)."""

    def test_no_ops_dirs(self, tmp_path: Path) -> None:
        root = tmp_path / ".agent"
        root.mkdir()

        result = _check_group_permissions(root)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_single_user_setup(self, tmp_path: Path) -> None:
        """When .ops group is the user's primary group, it's single-user."""
        root = _make_full_agent_dir(tmp_path)

        # Default — dirs are owned by the user's primary group
        result = _check_group_permissions(root)
        assert result.status == "ok"
        assert "Single-user" in result.message

    def test_shared_group_correct(self, tmp_path: Path) -> None:
        """Shared group with correct permissions passes."""
        import grp
        import stat

        root = _make_full_agent_dir(tmp_path)
        ops_dir = root / "tracker" / ".ops"

        # Find a group we're actually in (other than primary)
        current_gid = os.stat(ops_dir).st_gid
        fake_gid = current_gid + 1  # Simulate a shared group

        fake_stat = MagicMock()
        fake_stat.st_gid = fake_gid
        fake_stat.st_mode = stat.S_IRWXU | stat.S_IRWXG | stat.S_ISGID
        fake_stat.st_uid = os.getuid()

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = [os.environ.get("USER", "testuser")]

        with (
            patch.object(Path, "stat", return_value=fake_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name=os.environ.get("USER", "testuser"),
                    pw_gid=current_gid,
                ),
            ),
        ):
            result = _check_group_permissions(root)
        assert result.status == "ok"
        assert "correct" in result.message

    def test_missing_group_write_owned_auto_fixed(self, tmp_path: Path) -> None:
        """Shared group without group-write, dir owned by us → auto-fixed."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        current_gid = os.stat(root / "tracker" / ".ops").st_gid
        fake_gid = current_gid + 1

        fake_stat = MagicMock()
        fake_stat.st_gid = fake_gid
        fake_stat.st_mode = stat.S_IRWXU | stat.S_IRGRP  # No group write
        fake_stat.st_uid = os.getuid()

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = [os.environ.get("USER", "testuser")]

        with (
            patch.object(Path, "stat", return_value=fake_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name=os.environ.get("USER", "testuser"),
                    pw_gid=current_gid,
                ),
            ),
            patch("hypergumbo_tracker.setup.os.chmod") as mock_chmod,
        ):
            result = _check_group_permissions(root)
        assert result.status == "fixed"
        assert mock_chmod.call_count > 0

    def test_user_not_in_group(self, tmp_path: Path) -> None:
        """User not in the shared group is an error."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        current_gid = os.stat(root / "tracker" / ".ops").st_gid
        fake_gid = current_gid + 1

        fake_stat = MagicMock()
        fake_stat.st_gid = fake_gid
        fake_stat.st_mode = stat.S_IRWXU | stat.S_IRWXG | stat.S_ISGID
        fake_stat.st_uid = os.getuid()

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = ["someone_else"]  # Current user not in group

        with (
            patch.object(Path, "stat", return_value=fake_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name="testuser",
                    pw_gid=current_gid,
                ),
            ),
        ):
            result = _check_group_permissions(root)
        assert result.status == "error"
        assert "not in group" in str(result.details)

    def test_unknown_gid(self, tmp_path: Path) -> None:
        """Directory owned by a gid with no group entry."""
        root = _make_full_agent_dir(tmp_path)
        current_gid = os.stat(root / "tracker" / ".ops").st_gid
        fake_gid = current_gid + 1

        fake_stat = MagicMock()
        fake_stat.st_gid = fake_gid
        fake_stat.st_mode = 0
        fake_stat.st_uid = os.getuid()

        with (
            patch.object(Path, "stat", return_value=fake_stat),
            patch(
                "hypergumbo_tracker.setup.grp.getgrgid",
                side_effect=KeyError("unknown gid"),
            ),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name="testuser",
                    pw_gid=current_gid,
                ),
            ),
        ):
            result = _check_group_permissions(root)
        assert result.status == "error"
        assert "unknown gid" in str(result.details)
        # Falls back to placeholder when group name can't be resolved
        assert "sudo chgrp -R GROUP" in str(result.details)

    def test_group_member_lookup_keyerror(self, tmp_path: Path) -> None:
        """KeyError when looking up group members is caught silently."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        current_gid = os.stat(root / "tracker" / ".ops").st_gid
        fake_gid = current_gid + 1

        fake_stat = MagicMock()
        fake_stat.st_gid = fake_gid
        fake_stat.st_mode = stat.S_IRWXU | stat.S_IRWXG | stat.S_ISGID
        fake_stat.st_uid = os.getuid()

        fake_grp_name_only = MagicMock()
        fake_grp_name_only.gr_name = "project-dev"

        def getgrgid_side_effect(gid):
            # First call per dir gets name, second gets members
            if not hasattr(getgrgid_side_effect, "_calls"):
                getgrgid_side_effect._calls = 0
            getgrgid_side_effect._calls += 1
            # Odd calls return name, even calls raise KeyError
            if getgrgid_side_effect._calls % 2 == 1:
                return fake_grp_name_only
            raise KeyError("no such gid")

        with (
            patch.object(Path, "stat", return_value=fake_stat),
            patch(
                "hypergumbo_tracker.setup.grp.getgrgid",
                side_effect=getgrgid_side_effect,
            ),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name="testuser",
                    pw_gid=current_gid,
                ),
            ),
        ):
            result = _check_group_permissions(root)
        # KeyError on member lookup is silently caught — no member
        # check problems added, permissions are correct, so it passes.
        assert result.status == "ok"

    def test_git_dirs_checked_when_repo_root_given(self, tmp_path: Path) -> None:
        """When repo_root is given, .git/ subdirs are included in checks."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        repo_root = tmp_path
        git_dir = repo_root / ".git"
        for sub in ("refs/heads", "refs/tags", "objects", "logs"):
            (git_dir / sub).mkdir(parents=True)

        current_gid = os.stat(root / "tracker" / ".ops").st_gid
        fake_gid = current_gid + 1

        # .ops dirs are fine (correct group), but .git dirs are wrong
        real_ops = {
            str(root / "tracker" / ".ops"),
            str(root / "tracker-workspace"),
            str(root / "tracker-workspace" / ".ops"),
            str(root / "tracker-workspace" / "stealth"),
        }

        good_stat = MagicMock()
        good_stat.st_gid = fake_gid
        good_stat.st_mode = (
            stat.S_IFDIR | stat.S_IRWXU | stat.S_IRWXG | stat.S_ISGID
        )
        good_stat.st_uid = os.getuid()

        bad_stat = MagicMock()
        bad_stat.st_gid = fake_gid
        bad_stat.st_mode = (
            stat.S_IFDIR | stat.S_IRWXU | stat.S_IRGRP  # No group write
        )
        bad_stat.st_uid = os.getuid() + 1  # Not owned by us → can't auto-fix

        original_stat = Path.stat

        def selective_stat(self, *args, **kwargs):
            if str(self) in real_ops:
                return good_stat
            if ".git" in str(self):
                return bad_stat
            return original_stat(self, *args, **kwargs)

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = [os.environ.get("USER", "testuser")]

        with (
            patch.object(Path, "stat", selective_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name=os.environ.get("USER", "testuser"),
                    pw_gid=current_gid,
                ),
            ),
        ):
            result = _check_group_permissions(root, repo_root=repo_root)
        assert result.status == "error"
        assert "group-write" in str(result.details)
        # Fix commands include .git/ paths
        assert "sudo chgrp -R project-dev .git/" in str(result.details)
        assert "sudo chmod -R g+w .git/" in str(result.details)
        assert "sudo find .git/ -type d -exec chmod g+s" in str(result.details)

    def test_owned_dir_auto_fixed(self, tmp_path: Path) -> None:
        """Dir owned by current user with wrong perms → auto-fixed."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        current_gid = os.stat(root / "tracker" / ".ops").st_gid
        fake_gid = current_gid + 1
        current_uid = os.getuid()

        fake_stat = MagicMock()
        fake_stat.st_gid = fake_gid
        fake_stat.st_mode = stat.S_IRWXU | stat.S_IRGRP  # Missing g+w and setgid
        fake_stat.st_uid = current_uid  # We own the dir

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = [os.environ.get("USER", "testuser")]

        with (
            patch.object(Path, "stat", return_value=fake_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name=os.environ.get("USER", "testuser"),
                    pw_gid=current_gid,
                ),
            ),
            patch("hypergumbo_tracker.setup.os.chmod") as mock_chmod,
        ):
            result = _check_group_permissions(root)
        assert result.status == "fixed"
        assert "Auto-fixed" in result.message
        assert mock_chmod.call_count > 0

    def test_not_owned_stays_advisory(self, tmp_path: Path) -> None:
        """Dir NOT owned by current user → still advisory."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        current_gid = os.stat(root / "tracker" / ".ops").st_gid
        fake_gid = current_gid + 1
        current_uid = os.getuid()

        fake_stat = MagicMock()
        fake_stat.st_gid = fake_gid
        fake_stat.st_mode = stat.S_IRWXU | stat.S_IRGRP  # Missing g+w
        fake_stat.st_uid = current_uid + 1  # Someone else owns it

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = [os.environ.get("USER", "testuser")]

        with (
            patch.object(Path, "stat", return_value=fake_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name=os.environ.get("USER", "testuser"),
                    pw_gid=current_gid,
                ),
            ),
        ):
            result = _check_group_permissions(root)
        assert result.status == "error"
        assert "sudo" in str(result.details)

    def test_mixed_owned_and_unowned(self, tmp_path: Path) -> None:
        """Mix of owned and unowned dirs → error with auto-fixed details."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        current_gid = os.stat(root / "tracker" / ".ops").st_gid
        fake_gid = current_gid + 1
        current_uid = os.getuid()

        owned_dirs = {
            str(root / "tracker" / ".ops"),
            str(root / "tracker-workspace"),
        }

        def selective_stat(self, *args, **kwargs):
            m = MagicMock()
            m.st_gid = fake_gid
            m.st_mode = stat.S_IRWXU | stat.S_IRGRP  # Missing g+w and setgid
            if str(self) in owned_dirs:
                m.st_uid = current_uid
            else:
                m.st_uid = current_uid + 1
            return m

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = [os.environ.get("USER", "testuser")]

        with (
            patch.object(Path, "stat", selective_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name=os.environ.get("USER", "testuser"),
                    pw_gid=current_gid,
                ),
            ),
            patch("hypergumbo_tracker.setup.os.chmod"),
        ):
            result = _check_group_permissions(root)
        # Still error because some dirs need sudo
        assert result.status == "error"
        # But mentions auto-fixed dirs
        assert "Auto-fixed" in str(result.details)

    def test_chmod_fails_falls_back(self, tmp_path: Path) -> None:
        """chmod fails on owned dir → falls back to sudo advisory."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        current_gid = os.stat(root / "tracker" / ".ops").st_gid
        fake_gid = current_gid + 1
        current_uid = os.getuid()

        fake_stat = MagicMock()
        fake_stat.st_gid = fake_gid
        fake_stat.st_mode = stat.S_IRWXU | stat.S_IRGRP  # Missing g+w
        fake_stat.st_uid = current_uid

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = [os.environ.get("USER", "testuser")]

        with (
            patch.object(Path, "stat", return_value=fake_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name=os.environ.get("USER", "testuser"),
                    pw_gid=current_gid,
                ),
            ),
            patch(
                "hypergumbo_tracker.setup.os.chmod",
                side_effect=OSError("not allowed"),
            ),
        ):
            result = _check_group_permissions(root)
        assert result.status == "error"
        assert "sudo" in str(result.details)

    def test_user_not_in_group_always_sudo(self, tmp_path: Path) -> None:
        """User not in group → always requires sudo (usermod), never auto-fixable."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        current_gid = os.stat(root / "tracker" / ".ops").st_gid
        fake_gid = current_gid + 1
        current_uid = os.getuid()

        fake_stat = MagicMock()
        fake_stat.st_gid = fake_gid
        fake_stat.st_mode = stat.S_IRWXU | stat.S_IRWXG | stat.S_ISGID
        fake_stat.st_uid = current_uid  # We own it

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = ["someone_else"]  # Current user not in group

        with (
            patch.object(Path, "stat", return_value=fake_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name="testuser",
                    pw_gid=current_gid,
                ),
            ),
        ):
            result = _check_group_permissions(root)
        assert result.status == "error"
        assert "not in group" in str(result.details)

    def test_git_dirs_skipped_without_repo_root(self, tmp_path: Path) -> None:
        """Without repo_root, .git/ dirs are not checked."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        # Create .git dirs that would fail — but repo_root is None
        git_dir = tmp_path / ".git"
        for sub in ("refs/heads", "refs/tags", "objects", "logs"):
            (git_dir / sub).mkdir(parents=True)

        current_gid = os.stat(root / "tracker" / ".ops").st_gid
        fake_gid = current_gid + 1

        fake_stat = MagicMock()
        fake_stat.st_gid = fake_gid
        fake_stat.st_mode = stat.S_IRWXU | stat.S_IRWXG | stat.S_ISGID
        fake_stat.st_uid = os.getuid()

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = [os.environ.get("USER", "testuser")]

        with (
            patch.object(Path, "stat", return_value=fake_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name=os.environ.get("USER", "testuser"),
                    pw_gid=current_gid,
                ),
            ),
        ):
            result = _check_group_permissions(root)  # No repo_root
        # Only .ops dirs checked, all fine → passes
        assert result.status == "ok"

    def test_file_permissions_auto_fixed(self, tmp_path: Path) -> None:
        """Files in shared-group dirs that lack g+rw are auto-fixed."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        ops_dir = root / "tracker-workspace" / ".ops"
        # Create a file with no group-read/write
        test_file = ops_dir / "test-item.ops"
        test_file.write_text("test data")
        test_file.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 0600 — no group bits

        current_gid = os.stat(ops_dir).st_gid
        fake_gid = current_gid + 1
        current_uid = os.getuid()

        # Dirs have correct perms (shared group, g+rws)
        dir_stat = MagicMock()
        dir_stat.st_gid = fake_gid
        dir_stat.st_mode = (
            stat.S_IFDIR | stat.S_IRWXU | stat.S_IRWXG | stat.S_ISGID
        )
        dir_stat.st_uid = current_uid

        original_stat = Path.stat
        # Identify directories by known paths (avoid recursion via is_dir)
        dir_paths = {str(d) for d in [
            root / "tracker" / ".ops",
            root / "tracker-workspace",
            root / "tracker-workspace" / ".ops",
            root / "tracker-workspace" / "stealth",
        ]}

        def selective_stat(self, *args, **kwargs):
            if str(self) in dir_paths:
                return dir_stat
            return original_stat(self, *args, **kwargs)

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = [os.environ.get("USER", "testuser")]

        with (
            patch.object(Path, "stat", selective_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name=os.environ.get("USER", "testuser"),
                    pw_gid=current_gid,
                ),
            ),
            patch("hypergumbo_tracker.setup.os.chmod") as mock_chmod,
        ):
            result = _check_group_permissions(root)
        # Dirs are fine, but file needed fixing
        assert result.status == "fixed"
        # At least one chmod call was for our test file
        file_chmod_calls = [
            c for c in mock_chmod.call_args_list
            if str(test_file) in str(c)
        ]
        assert len(file_chmod_calls) >= 1

    def test_file_stat_oserror_skipped(self, tmp_path: Path) -> None:
        """OSError when stat()-ing a file in .ops dir is caught gracefully."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        ops_dir = root / "tracker-workspace" / ".ops"
        test_file = ops_dir / "test-item.ops"
        test_file.write_text("test data")

        current_gid = os.stat(ops_dir).st_gid
        fake_gid = current_gid + 1
        current_uid = os.getuid()

        dir_stat = MagicMock()
        dir_stat.st_gid = fake_gid
        dir_stat.st_mode = (
            stat.S_IFDIR | stat.S_IRWXU | stat.S_IRWXG | stat.S_ISGID
        )
        dir_stat.st_uid = current_uid

        original_stat = Path.stat
        dir_paths = {str(d) for d in [
            root / "tracker" / ".ops",
            root / "tracker-workspace",
            root / "tracker-workspace" / ".ops",
            root / "tracker-workspace" / "stealth",
        ]}

        file_path_str = str(test_file)

        def selective_stat(self, *args, **kwargs):
            if str(self) in dir_paths:
                return dir_stat
            if str(self) == file_path_str:
                raise OSError("permission denied")
            return original_stat(self, *args, **kwargs)

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = [os.environ.get("USER", "testuser")]

        with (
            patch.object(Path, "stat", selective_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name=os.environ.get("USER", "testuser"),
                    pw_gid=current_gid,
                ),
            ),
        ):
            result = _check_group_permissions(root)
        # File stat failed silently, dirs are fine
        assert result.status == "ok"

    def test_file_chmod_oserror_advisory(self, tmp_path: Path) -> None:
        """OSError when chmod-ing a file produces advisory message."""
        import stat

        root = _make_full_agent_dir(tmp_path)
        ops_dir = root / "tracker-workspace" / ".ops"
        test_file = ops_dir / "test-item.ops"
        test_file.write_text("test data")
        test_file.chmod(stat.S_IRUSR | stat.S_IWUSR)  # 0600

        current_gid = os.stat(ops_dir).st_gid
        fake_gid = current_gid + 1
        current_uid = os.getuid()

        dir_stat = MagicMock()
        dir_stat.st_gid = fake_gid
        dir_stat.st_mode = (
            stat.S_IFDIR | stat.S_IRWXU | stat.S_IRWXG | stat.S_ISGID
        )
        dir_stat.st_uid = current_uid

        original_stat = Path.stat
        dir_paths = {str(d) for d in [
            root / "tracker" / ".ops",
            root / "tracker-workspace",
            root / "tracker-workspace" / ".ops",
            root / "tracker-workspace" / "stealth",
        ]}

        def selective_stat(self, *args, **kwargs):
            if str(self) in dir_paths:
                return dir_stat
            return original_stat(self, *args, **kwargs)

        fake_grp = MagicMock()
        fake_grp.gr_name = "project-dev"
        fake_grp.gr_mem = [os.environ.get("USER", "testuser")]

        with (
            patch.object(Path, "stat", selective_stat),
            patch("hypergumbo_tracker.setup.grp.getgrgid", return_value=fake_grp),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(
                    pw_name=os.environ.get("USER", "testuser"),
                    pw_gid=current_gid,
                ),
            ),
            patch(
                "hypergumbo_tracker.setup.os.chmod",
                side_effect=OSError("permission denied"),
            ),
        ):
            result = _check_group_permissions(root)
        # File chmod failed → error with sudo advisory
        assert result.status == "error"
        assert "group-read/write" in str(result.details)


# ---------------------------------------------------------------------------
# Check #12b: core.sharedRepository
# ---------------------------------------------------------------------------


class TestCheckSharedRepository:
    """Tests for _check_shared_repository (check #12b)."""

    def test_no_repo_root(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_shared_repository(root, repo_root=None)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_single_user_setup(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        with patch(
            "hypergumbo_tracker.setup._detect_shared_group", return_value=None
        ):
            result = _check_shared_repository(root, repo_root=tmp_path)
        assert result.status == "ok"
        assert "single-user" in result.message

    def test_already_set_group(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "subprocess.run",
                return_value=MagicMock(stdout="group\n", returncode=0),
            ),
        ):
            result = _check_shared_repository(root, repo_root=tmp_path)
        assert result.status == "ok"
        assert "'group'" in result.message

    def test_already_set_numeric_1(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "subprocess.run",
                return_value=MagicMock(stdout="1\n", returncode=0),
            ),
        ):
            result = _check_shared_repository(root, repo_root=tmp_path)
        assert result.status == "ok"

    def test_already_set_true(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "subprocess.run",
                return_value=MagicMock(stdout="true\n", returncode=0),
            ),
        ):
            result = _check_shared_repository(root, repo_root=tmp_path)
        assert result.status == "ok"

    def test_auto_fix_local(self, tmp_path: Path) -> None:
        """Not set → auto-fix with local config succeeds."""
        root = _make_full_agent_dir(tmp_path)
        # First call: git config --get returns empty (not set)
        # Second call: git config set succeeds
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "subprocess.run",
                side_effect=[
                    MagicMock(stdout="\n", returncode=1),  # --get returns empty
                    MagicMock(returncode=0),  # local set succeeds
                ],
            ),
        ):
            result = _check_shared_repository(root, repo_root=tmp_path)
        assert result.status == "fixed"
        assert "local" in result.message

    def test_auto_fix_global_fallback(self, tmp_path: Path) -> None:
        """Local config write fails → falls back to --global."""
        root = _make_full_agent_dir(tmp_path)
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "subprocess.run",
                side_effect=[
                    MagicMock(stdout="\n", returncode=1),  # --get: not set
                    subprocess.CalledProcessError(1, "git"),  # local set fails
                    MagicMock(returncode=0),  # global set succeeds
                ],
            ),
        ):
            result = _check_shared_repository(root, repo_root=tmp_path)
        assert result.status == "fixed"
        assert "global" in result.message

    def test_both_fix_attempts_fail(self, tmp_path: Path) -> None:
        """Both local and global set fail → warn."""
        root = _make_full_agent_dir(tmp_path)
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "subprocess.run",
                side_effect=[
                    MagicMock(stdout="\n", returncode=1),  # --get: not set
                    subprocess.CalledProcessError(1, "git"),  # local fails
                    subprocess.CalledProcessError(1, "git"),  # global fails
                ],
            ),
        ):
            result = _check_shared_repository(root, repo_root=tmp_path)
        assert result.status == "warn"
        assert "permission denied" in result.message

    def test_read_config_oserror(self, tmp_path: Path) -> None:
        """OSError reading git config → warn."""
        root = _make_full_agent_dir(tmp_path)
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "subprocess.run",
                side_effect=OSError("git not found"),
            ),
        ):
            result = _check_shared_repository(root, repo_root=tmp_path)
        assert result.status == "warn"
        assert "Could not read" in result.message

    def test_read_config_timeout(self, tmp_path: Path) -> None:
        """TimeoutExpired reading git config → warn."""
        root = _make_full_agent_dir(tmp_path)
        with (
            patch(
                "hypergumbo_tracker.setup._detect_shared_group", return_value=9999
            ),
            patch(
                "subprocess.run",
                side_effect=subprocess.TimeoutExpired("git", 5),
            ),
        ):
            result = _check_shared_repository(root, repo_root=tmp_path)
        assert result.status == "warn"


# ---------------------------------------------------------------------------
# Check #13: .ops/ writable
# ---------------------------------------------------------------------------


class TestCheckOpsWritable:
    """Tests for _check_ops_writable (check #13)."""

    def test_all_writable(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_ops_writable(root)
        assert result.status == "ok"

    def test_not_writable(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        ops_dir = root / "tracker" / ".ops"
        with patch("hypergumbo_tracker.setup.os.access", return_value=False):
            result = _check_ops_writable(root)
        assert result.status == "error"

    def test_missing_dirs_ignored(self, tmp_path: Path) -> None:
        root = tmp_path / ".agent"
        root.mkdir()
        # No .ops dirs exist
        result = _check_ops_writable(root)
        assert result.status == "ok"


# ---------------------------------------------------------------------------
# Check #14: Git textconv
# ---------------------------------------------------------------------------


class TestCheckTextconv:
    """Tests for _check_textconv (check #14)."""

    def test_no_git_repo(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_textconv(root, None)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_already_configured(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        # Create .gitattributes with both lines in .ops dirs
        for ops_dir in [
            root / "tracker" / ".ops",
            root / "tracker-workspace" / ".ops",
        ]:
            (ops_dir / ".gitattributes").write_text(
                "*.ops merge=union\n*.ops diff=tracker\n"
            )
        # Root .gitattributes also needs the entries
        root_ga = tmp_path / ".gitattributes"
        root_ga.write_text(
            ".agent/tracker/.ops/.*.ops             linguist-generated  merge=union  diff=tracker\n"
            ".agent/tracker-workspace/.ops/.*.ops   linguist-generated  merge=union  diff=tracker\n"
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "hypergumbo-tracker textconv\n"
        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch("hypergumbo_tracker.setup.subprocess.run", return_value=mock_result),
        ):
            result = _check_textconv(root, tmp_path)
        assert result.status == "ok"

    def test_driver_not_set(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        # Pre-populate .gitattributes with diff line so only the driver is fixed
        for ops_dir in [
            root / "tracker" / ".ops",
            root / "tracker-workspace" / ".ops",
        ]:
            (ops_dir / ".gitattributes").write_text("*.ops diff=tracker\n")

        call_count = 0

        def mock_run(cmd, **kwargs):
            nonlocal call_count
            call_count += 1
            result = MagicMock()
            if call_count == 1:
                # First call: check config — not set
                result.returncode = 1
                result.stdout = ""
            else:
                # Second call: set config — success
                result.returncode = 0
                result.stdout = ""
            return result

        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch("hypergumbo_tracker.setup.subprocess.run", side_effect=mock_run),
        ):
            result = _check_textconv(root, tmp_path)
        assert result.status == "fixed"

    def test_git_command_fails(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch(
                "hypergumbo_tracker.setup.subprocess.run",
                side_effect=FileNotFoundError("git not found"),
            ),
        ):
            result = _check_textconv(root, tmp_path)
        assert result.status == "warn"
        assert "could not configure" in result.message.lower()

    def test_git_config_set_fails(self, tmp_path: Path) -> None:
        """Local and global config both fail — falls through to warn."""
        root = _make_full_agent_dir(tmp_path)

        call_count = 0

        def mock_run(cmd, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                # Check config — not set
                result = MagicMock()
                result.returncode = 1
                result.stdout = ""
                return result
            # Both local and global set fail
            raise subprocess.CalledProcessError(1, cmd)

        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch("hypergumbo_tracker.setup.subprocess.run", side_effect=mock_run),
        ):
            result = _check_textconv(root, tmp_path)
        assert result.status == "warn"

    def test_diff_line_created(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        # Driver already configured, but no diff line in .gitattributes
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "hypergumbo-tracker textconv\n"
        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch("hypergumbo_tracker.setup.subprocess.run", return_value=mock_result),
        ):
            result = _check_textconv(root, tmp_path)
        assert result.status == "fixed"
        for ops_dir in [
            root / "tracker" / ".ops",
            root / "tracker-workspace" / ".ops",
        ]:
            content = (ops_dir / ".gitattributes").read_text()
            assert "*.ops diff=tracker" in content

    def test_diff_line_appended_to_existing(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        ga = root / "tracker" / ".ops" / ".gitattributes"
        ga.write_text("*.ops merge=union")
        (root / "tracker-workspace" / ".ops" / ".gitattributes").write_text(
            "*.ops merge=union\n*.ops diff=tracker\n"
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "textconv-driver\n"
        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch("hypergumbo_tracker.setup.subprocess.run", return_value=mock_result),
        ):
            result = _check_textconv(root, tmp_path)
        assert result.status == "fixed"
        content = ga.read_text()
        assert "*.ops merge=union" in content
        assert "*.ops diff=tracker" in content

    def test_safe_directory_auto_fixed(self, tmp_path: Path) -> None:
        """safe.directory is auto-added, then textconv is configured."""
        root = _make_full_agent_dir(tmp_path)
        for ops_dir in [
            root / "tracker" / ".ops",
            root / "tracker-workspace" / ".ops",
        ]:
            (ops_dir / ".gitattributes").write_text("*.ops diff=tracker\n")
        # Provide root gitattributes so only safe.directory is the fix
        root_ga = tmp_path / ".gitattributes"
        root_ga.write_text(
            ".agent/tracker/.ops/.*.ops             linguist-generated  merge=union  diff=tracker\n"
            ".agent/tracker-workspace/.ops/.*.ops   linguist-generated  merge=union  diff=tracker\n"
        )

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "hypergumbo-tracker textconv\n"
        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=True),
            patch("hypergumbo_tracker.setup.subprocess.run", return_value=mock_result),
        ):
            result = _check_textconv(root, tmp_path)
        # safe.directory auto-fix counts as a fix even when textconv was ok
        assert result.status == "fixed"
        assert "1 fix" in result.message

    def test_local_config_not_writable_warns_and_never_writes_global(
        self, tmp_path: Path
    ) -> None:
        """Local git config not writable — WARNS; must never write --global.

        A ``--global`` fallback would leak a per-repo diff driver into the
        user's machine-wide gitconfig, where it applies to every other repo
        and outlives this checkout. A per-repo concern stays per-repo; if it
        cannot be set locally the check says so.
        """
        root = _make_full_agent_dir(tmp_path)
        for ops_dir in [
            root / "tracker" / ".ops",
            root / "tracker-workspace" / ".ops",
        ]:
            (ops_dir / ".gitattributes").write_text("*.ops diff=tracker\n")

        calls: list[list[str]] = []

        def mock_run(cmd, **kwargs):
            calls.append(list(cmd))
            if len(calls) == 1:
                # Check config — not set
                result = MagicMock()
                result.returncode = 1
                result.stdout = ""
                return result
            # Every write attempt fails (local .git/config not writable)
            raise subprocess.CalledProcessError(1, cmd)

        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch("hypergumbo_tracker.setup.subprocess.run", side_effect=mock_run),
        ):
            result = _check_textconv(root, tmp_path)

        assert result.status == "warn"
        assert "not writable" in result.message
        # The load-bearing assertion: no --global anywhere in what we ran.
        assert not any("--global" in c for c in calls), (
            f"attempted a machine-wide config write: {calls}"
        )
        # And the warning must tell the user how to fix it themselves.
        assert any("git config --local" in d for d in result.details)


class TestTextconvBehaviouralVerification:
    """_check_textconv must report a configured-but-broken driver as a problem.

    Presence of the config KEY is only a proxy: a check that stops there
    reports "Git textconv driver ✓" while the configured command does not
    exist and `git log -p` exits 128 repo-wide. Running the driver is the
    behaviour.
    """

    def test_broken_driver_is_reported_as_warn_not_ok(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        # A real op log must exist, else there is nothing to probe with.
        ops = root / "tracker" / ".ops" / ".WI-probe-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg.ops"
        ops.parent.mkdir(parents=True, exist_ok=True)
        ops.write_text("- op: create  # a1b2\n  nonce: a1b2  # a1b2\n")
        for d in (root / "tracker" / ".ops", root / "tracker-workspace" / ".ops"):
            (d / ".gitattributes").write_text("*.ops merge=union\n*.ops diff=tracker\n")

        cfg = MagicMock()
        cfg.returncode = 0
        cfg.stdout = "hypergumbo-tracker textconv\n"
        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch("hypergumbo_tracker.setup.subprocess.run", return_value=cfg),
            patch(
                "hypergumbo_tracker.setup._verify_textconv_runs",
                return_value="driver exited 2: invalid choice: 'textconv'",
            ),
        ):
            result = _check_textconv(root, tmp_path)

        assert result.status == "warn"
        assert "does NOT work" in result.message
        joined = " ".join(result.details)
        assert "invalid choice" in joined
        # The report must name the user-visible consequence, not just the error.
        assert "git log -p" in joined

    def test_healthy_driver_reports_verified(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        ops = root / "tracker" / ".ops" / ".WI-probe-aaaaa-bbbbb-ccccc-ddddd-eeeee-fffff-ggggg.ops"
        ops.parent.mkdir(parents=True, exist_ok=True)
        ops.write_text("- op: create  # a1b2\n  nonce: a1b2  # a1b2\n")
        for d in (root / "tracker" / ".ops", root / "tracker-workspace" / ".ops"):
            (d / ".gitattributes").write_text("*.ops merge=union\n*.ops diff=tracker\n")

        cfg = MagicMock()
        cfg.returncode = 0
        cfg.stdout = "hypergumbo-tracker textconv\n"
        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch("hypergumbo_tracker.setup.subprocess.run", return_value=cfg),
            patch("hypergumbo_tracker.setup._verify_textconv_runs", return_value=None),
        ):
            result = _check_textconv(root, tmp_path)

        # "fixed" when this fixture also needed root .gitattributes lines added,
        # "ok" when it did not — either way the driver was VERIFIED, not just
        # found configured, and the message must say so.
        assert result.status in ("ok", "fixed")
        assert "verified" in result.message


class TestRootGitattributes:
    """Tests for root .gitattributes management in _check_textconv."""

    def test_root_gitattributes_created(self, tmp_path: Path) -> None:
        """Missing root .gitattributes entries are auto-added."""
        root = _make_full_agent_dir(tmp_path)
        for ops_dir in [
            root / "tracker" / ".ops",
            root / "tracker-workspace" / ".ops",
        ]:
            (ops_dir / ".gitattributes").write_text("*.ops diff=tracker\n")
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "hypergumbo-tracker textconv\n"
        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch("hypergumbo_tracker.setup.subprocess.run", return_value=mock_result),
        ):
            result = _check_textconv(root, tmp_path)
        assert result.status == "fixed"
        root_ga = tmp_path / ".gitattributes"
        assert root_ga.exists()
        content = root_ga.read_text()
        assert "linguist-generated" in content
        assert "diff=tracker" in content

    def test_root_gitattributes_no_trailing_newline(self, tmp_path: Path) -> None:
        """Root .gitattributes without trailing newline gets one before append."""
        root = _make_full_agent_dir(tmp_path)
        for ops_dir in [
            root / "tracker" / ".ops",
            root / "tracker-workspace" / ".ops",
        ]:
            (ops_dir / ".gitattributes").write_text("*.ops diff=tracker\n")
        root_ga = tmp_path / ".gitattributes"
        root_ga.write_text("some-other-rule")  # No trailing newline
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "hypergumbo-tracker textconv\n"
        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch("hypergumbo_tracker.setup.subprocess.run", return_value=mock_result),
        ):
            result = _check_textconv(root, tmp_path)
        assert result.status == "fixed"
        content = root_ga.read_text()
        # Ensure entries start on a new line
        assert "\nsome-other-rule" not in content or "some-other-rule\n" in content

    def test_root_gitattributes_partial(self, tmp_path: Path) -> None:
        """Only missing lines are appended to existing root .gitattributes."""
        root = _make_full_agent_dir(tmp_path)
        for ops_dir in [
            root / "tracker" / ".ops",
            root / "tracker-workspace" / ".ops",
        ]:
            (ops_dir / ".gitattributes").write_text("*.ops diff=tracker\n")
        # Only one of the two lines exists
        root_ga = tmp_path / ".gitattributes"
        root_ga.write_text(
            ".agent/tracker/.ops/.*.ops             linguist-generated  merge=union  diff=tracker\n"
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "hypergumbo-tracker textconv\n"
        with (
            patch("hypergumbo_tracker.setup._ensure_safe_directory", return_value=False),
            patch("hypergumbo_tracker.setup.subprocess.run", return_value=mock_result),
        ):
            result = _check_textconv(root, tmp_path)
        assert result.status == "fixed"
        content = root_ga.read_text()
        assert "tracker-workspace" in content


class TestEnsureSafeDirectory:
    """Tests for _ensure_safe_directory."""

    def test_no_dubious_ownership(self, tmp_path: Path) -> None:
        """Repo is trusted — no fix needed."""
        mock_result = MagicMock()
        mock_result.stderr = ""
        with patch("hypergumbo_tracker.setup.subprocess.run", return_value=mock_result):
            assert _ensure_safe_directory(tmp_path) is False

    def test_dubious_ownership_fixed(self, tmp_path: Path) -> None:
        """Repo has dubious ownership — safe.directory is added."""
        call_count = 0

        def mock_run(cmd, **kwargs):
            nonlocal call_count
            call_count += 1
            result = MagicMock()
            if call_count == 1:
                # git status — dubious ownership
                result.stderr = (
                    "fatal: detected dubious ownership in repository at '/foo'"
                )
            else:
                # git config --global --add safe.directory — success
                result.returncode = 0
            return result

        with patch("hypergumbo_tracker.setup.subprocess.run", side_effect=mock_run):
            assert _ensure_safe_directory(tmp_path) is True

    def test_dubious_ownership_fix_fails(self, tmp_path: Path) -> None:
        """Repo has dubious ownership but git config fails."""
        call_count = 0

        def mock_run(cmd, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                result = MagicMock()
                result.stderr = (
                    "fatal: detected dubious ownership in repository at '/foo'"
                )
                return result
            raise subprocess.CalledProcessError(1, cmd)

        with patch("hypergumbo_tracker.setup.subprocess.run", side_effect=mock_run):
            assert _ensure_safe_directory(tmp_path) is False

    def test_git_not_found(self, tmp_path: Path) -> None:
        """git binary not found — returns False."""
        with patch(
            "hypergumbo_tracker.setup.subprocess.run",
            side_effect=FileNotFoundError("git not found"),
        ):
            assert _ensure_safe_directory(tmp_path) is False


# ---------------------------------------------------------------------------
# Check #15: Existing data
# ---------------------------------------------------------------------------


class TestCheckExistingData:
    """Tests for _check_existing_data (check #15)."""

    def test_no_ops_files(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        result = _check_existing_data(root)
        assert result.status == "ok"
        assert "no existing data" in result.message.lower()

    def test_valid_ops(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(root)
        # Create a valid .ops file
        ops_dir = root / "tracker" / ".ops"
        ops_file = ops_dir / ".test-id.ops"
        ops_file.write_text(
            textwrap.dedent("""\
            - op: create  # abc1
              at: "2026-01-01T00:00:00Z"  # abc2
              by: agent  # abc3
              actor: test_agent  # abc4
              clock: 1  # abc5
              nonce: a1b2  # abc6
              data:  # abc7
                kind: work_item  # abc8
                title: "Test item"  # abc9
                status: todo_hard  # abc10
                priority: 2  # abc11
            """)
        )
        from hypergumbo_tracker.validation import ValidationResult

        with patch(
            "hypergumbo_tracker.setup.validate_all",
            return_value=ValidationResult(),
        ):
            result = _check_existing_data(root)
        assert result.status == "ok"
        assert "validates cleanly" in result.message.lower()

    def test_ops_with_errors(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        ops_file = root / "tracker" / ".ops" / ".test-id.ops"
        ops_file.write_text("not valid ops content\n")
        from hypergumbo_tracker.validation import ValidationResult

        vr = ValidationResult(errors=["bad data"], warnings=["minor issue"])
        with patch("hypergumbo_tracker.setup.validate_all", return_value=vr):
            result = _check_existing_data(root)
        assert result.status == "error"
        assert "1 error" in result.message

    def test_ops_with_warnings_only(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        ops_file = root / "tracker" / ".ops" / ".test-id.ops"
        ops_file.write_text("content\n")
        from hypergumbo_tracker.validation import ValidationResult

        vr = ValidationResult(warnings=["minor issue"])
        with patch("hypergumbo_tracker.setup.validate_all", return_value=vr):
            result = _check_existing_data(root)
        assert result.status == "warn"

    def test_many_errors_truncated(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        ops_file = root / "tracker" / ".ops" / ".test-id.ops"
        ops_file.write_text("content\n")
        from hypergumbo_tracker.validation import ValidationResult

        vr = ValidationResult(errors=[f"error {i}" for i in range(15)])
        with patch("hypergumbo_tracker.setup.validate_all", return_value=vr):
            result = _check_existing_data(root)
        assert result.status == "error"
        assert any("and 5 more" in d for d in result.details)

    def test_many_warnings_truncated(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        ops_file = root / "tracker" / ".ops" / ".test-id.ops"
        ops_file.write_text("content\n")
        from hypergumbo_tracker.validation import ValidationResult

        vr = ValidationResult(warnings=[f"warn {i}" for i in range(15)])
        with patch("hypergumbo_tracker.setup.validate_all", return_value=vr):
            result = _check_existing_data(root)
        assert result.status == "warn"
        assert any("and 5 more" in d for d in result.details)


# ---------------------------------------------------------------------------
# Check #16: Tracker wrapper
# ---------------------------------------------------------------------------


class TestCheckTrackerWrapper:
    """Tests for _check_tracker_wrapper (check #16): auto-install shims.

    Run with a config that predates ``setup.create_wrapper_scripts`` (absent
    key: install, as before); :class:`TestWrapperShimsOptIn` covers the key.
    """

    def test_no_repo(self) -> None:
        result = _check_tracker_wrapper(None)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_both_wrappers_exist_and_executable(self, tmp_path: Path) -> None:
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        for name in ("tracker", "tracker-textconv"):
            wrapper = scripts / name
            wrapper.write_text("#!/bin/bash\nexec htrac \"$@\"")
            wrapper.chmod(0o755)
        result = _check_tracker_wrapper(tmp_path, _config_without_setup_keys())
        assert result.status == "ok"
        assert "found" in result.message

    def test_wrapper_exists_not_executable(self, tmp_path: Path) -> None:
        """Existing non-executable wrapper gets permissions fixed."""
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        for name in ("tracker", "tracker-textconv"):
            wrapper = scripts / name
            wrapper.write_text("#!/bin/bash\nexec htrac \"$@\"")
            wrapper.chmod(0o644)
        result = _check_tracker_wrapper(tmp_path, _config_without_setup_keys())
        assert result.status == "fixed"
        assert "fixed permissions" in str(result.details)
        # Both should now be executable
        assert os.access(scripts / "tracker", os.X_OK)
        assert os.access(scripts / "tracker-textconv", os.X_OK)

    def test_wrapper_missing_auto_installed(self, tmp_path: Path) -> None:
        """Missing wrappers are auto-created with correct content."""
        result = _check_tracker_wrapper(tmp_path, _config_without_setup_keys())
        assert result.status == "fixed"
        assert "installed" in str(result.details)
        # Both shims should exist and be executable
        tracker = tmp_path / "scripts" / "tracker"
        textconv = tmp_path / "scripts" / "tracker-textconv"
        assert tracker.exists()
        assert textconv.exists()
        assert os.access(tracker, os.X_OK)
        assert os.access(textconv, os.X_OK)
        # Content should include key markers
        assert "hypergumbo-tracker" in tracker.read_text()
        assert "textconv_main" in textconv.read_text()

    def test_only_tracker_missing(self, tmp_path: Path) -> None:
        """Only the missing shim is installed; existing one is left alone."""
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        textconv = scripts / "tracker-textconv"
        textconv.write_text("#!/bin/bash\nexec htrac-tc \"$@\"")
        textconv.chmod(0o755)
        result = _check_tracker_wrapper(tmp_path, _config_without_setup_keys())
        assert result.status == "fixed"
        assert "scripts/tracker: installed" in str(result.details)
        # textconv should not be in actions
        assert "scripts/tracker-textconv" not in str(result.details)


class TestWrapperShimsOptIn:
    """The shims are installed only when the config asks for them."""

    @staticmethod
    def _config(**setup_keys: Any) -> Any:
        from hypergumbo_tracker.models import _parse_config_dict

        return _parse_config_dict(make_test_config_dict(setup=setup_keys))

    def test_built_in_defaults_install_none(self, tmp_path: Path) -> None:
        result = _check_tracker_wrapper(tmp_path)
        assert result.status == "ok"
        assert result.message == (
            "Wrapper shims not installed (setup.create_wrapper_scripts is off): "
            "use the htrac command"
        )
        assert not (tmp_path / "scripts").exists()

    def test_key_on_installs_both(self, tmp_path: Path) -> None:
        result = _check_tracker_wrapper(
            tmp_path, self._config(create_wrapper_scripts=True),
        )
        assert result.status == "fixed"
        assert os.access(tmp_path / "scripts" / "tracker", os.X_OK)
        assert os.access(tmp_path / "scripts" / "tracker-textconv", os.X_OK)

    def test_key_off_leaves_existing_shims_alone(self, tmp_path: Path) -> None:
        shim = tmp_path / "scripts" / "tracker"
        shim.parent.mkdir()
        shim.write_text("#!/bin/sh\n")
        shim.chmod(0o644)
        result = _check_tracker_wrapper(
            tmp_path, self._config(create_wrapper_scripts=False),
        )
        assert result.status == "ok"
        assert "present, not managed" in result.message
        assert not os.access(shim, os.X_OK)
        assert not (tmp_path / "scripts" / "tracker-textconv").exists()

    def test_fresh_repo_textconv_uses_the_console_script(self, tmp_path: Path) -> None:
        """No shim, and git's driver is the package's own command."""
        repo = tmp_path / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ):
            results = run_setup(repo / ".agent", repo_root=repo)
        assert not (repo / "scripts").exists()
        driver = subprocess.run(
            ["git", "-C", str(repo), "config", "diff.tracker.textconv"],  # noqa: S607
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert driver == "hypergumbo-tracker textconv"
        wrapper = next(r for r in results if r.name == "tracker_wrapper")
        assert "not installed" in wrapper.message

    def test_protected_config_decides(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Under host protection the key is read from the /etc copy."""
        repo = _git_repo_with_agent_dir(tmp_path)
        _opt_in(
            monkeypatch, tmp_path, repo,
            make_test_config_dict(setup={"create_wrapper_scripts": True}),
        )
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ):
            run_setup(repo / ".agent", repo_root=repo)
        assert (repo / "scripts" / "tracker").exists()


# ---------------------------------------------------------------------------
# Check #17: AGENTS.md
# ---------------------------------------------------------------------------


class TestInjectManagedBlock:
    """Tests for _inject_managed_block() helper."""

    def test_empty_content_appends(self) -> None:
        content, action = _inject_managed_block("")
        assert action == "injected"
        assert MANAGED_BLOCK_BEGIN in content
        assert MANAGED_BLOCK_END in content
        assert MANAGED_BLOCK_CONTENT in content

    def test_no_delimiters_appends_at_end(self) -> None:
        original = "# My Project\nSome text.\n"
        content, action = _inject_managed_block(original)
        assert action == "injected"
        assert content.startswith(original.rstrip("\n"))
        assert MANAGED_BLOCK_BEGIN in content

    def test_inserts_after_tracker_heading(self) -> None:
        original = "# Agent Instructions\n\n## Tracker\n\nOld content.\n"
        content, action = _inject_managed_block(original)
        assert action == "injected"
        # Block should appear after the ## Tracker heading
        tracker_idx = content.index("## Tracker")
        block_idx = content.index(MANAGED_BLOCK_BEGIN)
        assert block_idx > tracker_idx
        # Old content should still be there
        assert "Old content." in content

    def test_inserts_after_h3_tracker_heading(self) -> None:
        original = "# Instructions\n\n### Tracker\n\nOld content.\n"
        content, action = _inject_managed_block(original)
        assert action == "injected"
        tracker_idx = content.index("### Tracker")
        block_idx = content.index(MANAGED_BLOCK_BEGIN)
        assert block_idx > tracker_idx

    def test_replaces_existing_block(self) -> None:
        original = (
            f"# Doc\n\n{MANAGED_BLOCK_BEGIN}\nold stuff\n{MANAGED_BLOCK_END}\n\n# End\n"
        )
        content, action = _inject_managed_block(original)
        assert action == "updated"
        assert "old stuff" not in content
        assert MANAGED_BLOCK_CONTENT in content
        assert "# End" in content

    def test_idempotent_when_current(self) -> None:
        block = f"{MANAGED_BLOCK_BEGIN}\n{MANAGED_BLOCK_CONTENT}\n{MANAGED_BLOCK_END}"
        original = f"# Doc\n\n{block}\n"
        content, action = _inject_managed_block(original)
        assert action == ""
        assert content == original

    def test_with_policy_template(self) -> None:
        content, action = _inject_managed_block("# Doc\n", with_policy_template=True)
        assert action == "injected"
        assert _POLICY_TEMPLATE in content
        assert MANAGED_BLOCK_BEGIN in content

    def test_policy_template_not_added_on_update(self) -> None:
        """Policy template is only added on fresh injection, not on update."""
        original = (
            f"# Doc\n\n{MANAGED_BLOCK_BEGIN}\nold\n{MANAGED_BLOCK_END}\n"
        )
        content, action = _inject_managed_block(
            original, with_policy_template=True,
        )
        assert action == "updated"
        # Policy template is NOT injected on update (only on fresh inject)
        assert _POLICY_TEMPLATE not in content

    def test_no_trailing_newline_handled(self) -> None:
        content, action = _inject_managed_block("no newline")
        assert action == "injected"
        assert MANAGED_BLOCK_BEGIN in content


class TestCheckAgentsMd:
    """Tests for _check_agents_md (check #17)."""

    def test_no_repo(self) -> None:
        result = _check_agents_md(None)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_no_agents_md_creates_file(self, tmp_path: Path) -> None:
        result = _check_agents_md(tmp_path)
        assert result.status == "fixed"
        assert "created" in result.message
        content = (tmp_path / "AGENTS.md").read_text()
        assert MANAGED_BLOCK_BEGIN in content
        assert MANAGED_BLOCK_CONTENT in content
        assert MANAGED_BLOCK_END in content

    def test_no_agents_md_with_policy_template(self, tmp_path: Path) -> None:
        result = _check_agents_md(tmp_path, with_policy_template=True)
        assert result.status == "fixed"
        content = (tmp_path / "AGENTS.md").read_text()
        assert _POLICY_TEMPLATE in content

    def test_existing_file_gets_block_injected(self, tmp_path: Path) -> None:
        (tmp_path / "AGENTS.md").write_text("# Agent Instructions\n\nCustom policy.\n")
        result = _check_agents_md(tmp_path)
        assert result.status == "fixed"
        assert "injected" in result.message.lower()
        content = (tmp_path / "AGENTS.md").read_text()
        assert MANAGED_BLOCK_BEGIN in content
        assert "Custom policy." in content

    def test_existing_block_updated_when_stale(self, tmp_path: Path) -> None:
        stale = f"# Doc\n\n{MANAGED_BLOCK_BEGIN}\nold content\n{MANAGED_BLOCK_END}\n"
        (tmp_path / "AGENTS.md").write_text(stale)
        result = _check_agents_md(tmp_path)
        assert result.status == "fixed"
        assert "updated" in result.message.lower()
        content = (tmp_path / "AGENTS.md").read_text()
        assert "old content" not in content
        assert MANAGED_BLOCK_CONTENT in content

    def test_idempotent_when_block_current(self, tmp_path: Path) -> None:
        """Second run returns warn (not fixed) — block is up to date."""
        block = f"{MANAGED_BLOCK_BEGIN}\n{MANAGED_BLOCK_CONTENT}\n{MANAGED_BLOCK_END}"
        full = f"# Doc\n\n{block}\n"
        (tmp_path / "AGENTS.md").write_text(full)
        # A config without setup.check_engineering_rules: the rules are asked for.
        config = _config_without_setup_keys()
        result = _check_agents_md(tmp_path, config=config)
        # Block is current (no "fixed"), but governance concepts still missing
        assert result.status == "warn"
        assert "missing" in result.message.lower()
        # Run again — still warn, no file modifications
        content_before = (tmp_path / "AGENTS.md").read_text()
        result2 = _check_agents_md(tmp_path, config=config)
        content_after = (tmp_path / "AGENTS.md").read_text()
        assert content_before == content_after
        assert result2.status == "warn"

    def test_all_concepts_satisfied(self, tmp_path: Path) -> None:
        """When both managed block and governance concepts present → ok."""
        block = f"{MANAGED_BLOCK_BEGIN}\n{MANAGED_BLOCK_CONTENT}\n{MANAGED_BLOCK_END}"
        governance = textwrap.dedent("""\
        Assume structural until proven otherwise.
        Name the invariant before fixing.
        Follow TDD: Red, Green, Refactor.
        Write a failing test first.
        Must maintain 100% coverage with cov-fail-under.
        """)
        (tmp_path / "AGENTS.md").write_text(f"# Doc\n\n{block}\n\n{governance}\n")
        result = _check_agents_md(tmp_path)
        assert result.status == "ok"

    def test_claude_md_fallback(self, tmp_path: Path) -> None:
        (tmp_path / "CLAUDE.md").write_text("# Instructions\n")
        result = _check_agents_md(tmp_path)
        assert result.status == "fixed"
        content = (tmp_path / "CLAUDE.md").read_text()
        assert MANAGED_BLOCK_BEGIN in content

    def test_agents_md_preferred_over_claude_md(self, tmp_path: Path) -> None:
        (tmp_path / "AGENTS.md").write_text("# AGENTS\n")
        (tmp_path / "CLAUDE.md").write_text("# CLAUDE\n")
        result = _check_agents_md(tmp_path)
        assert result.status == "fixed"
        # Should modify AGENTS.md, not CLAUDE.md
        agents_content = (tmp_path / "AGENTS.md").read_text()
        claude_content = (tmp_path / "CLAUDE.md").read_text()
        assert MANAGED_BLOCK_BEGIN in agents_content
        assert MANAGED_BLOCK_BEGIN not in claude_content

    def test_managed_block_covers_tool_concepts(self, tmp_path: Path) -> None:
        """The managed block covers tool-usage concepts.

        Project-governance concepts (structural_fix_protocol, tdd_protocol,
        coverage_requirement) are intentionally NOT in the managed block —
        they belong in project-specific policy.
        """
        import re

        from hypergumbo_tracker.setup import TRACKER_CONCEPTS

        tool_concepts = {
            "context_protection", "task_selection", "commit_convention",
            "batching", "human_review_status",
        }
        for name in tool_concepts:
            concept = TRACKER_CONCEPTS[name]
            found = any(
                re.search(p, MANAGED_BLOCK_CONTENT, re.IGNORECASE)
                for p in concept["patterns"]
            )
            assert found, f"Managed block should cover tool concept '{name}'"

    def test_managed_block_warns_about_governance_concepts(self, tmp_path: Path) -> None:
        """After injection, governance concepts still show as missing warnings."""
        block = f"{MANAGED_BLOCK_BEGIN}\n{MANAGED_BLOCK_CONTENT}\n{MANAGED_BLOCK_END}"
        (tmp_path / "AGENTS.md").write_text(f"# Doc\n\n{block}\n")
        result = _check_agents_md(tmp_path, config=_config_without_setup_keys())
        # 3 governance concepts are missing: structural_fix, tdd, coverage
        assert result.status == "warn"
        assert "3" in result.message

    def test_preserves_surrounding_content(self, tmp_path: Path) -> None:
        original = (
            f"# Header\n\nBefore.\n\n"
            f"{MANAGED_BLOCK_BEGIN}\nold\n{MANAGED_BLOCK_END}\n\n"
            f"After.\n"
        )
        (tmp_path / "AGENTS.md").write_text(original)
        _check_agents_md(tmp_path)
        content = (tmp_path / "AGENTS.md").read_text()
        assert "# Header" in content
        assert "Before." in content
        assert "After." in content


#: Every status name a config in this package's tests uses, plus ``wontfix``,
#: which the generated text once named although no config ever defined it.
_STATUS_VOCABULARY = frozenset(TRACKER_TEST_STATUSES + ["wontfix"])


def _named_statuses(text: str) -> set[str]:
    """The statuses of :data:`_STATUS_VOCABULARY` that ``text`` names as one.

    A status is named in code form (`` `done` ``) or as an argument
    (``--status done``); the same word in prose ("the violated invariant") is
    not a status.
    """
    import re

    return {
        s for s in _STATUS_VOCABULARY
        if re.search(rf"(?:`|--status ){re.escape(s)}(?![\w-])", text)
    }


def _defaults_raw() -> dict[str, Any]:
    """A deep copy of the built-in default config, to edit."""
    import copy

    from hypergumbo_tracker.models import _DEFAULT_CONFIG_RAW

    return copy.deepcopy(_DEFAULT_CONFIG_RAW)


def _config_without_setup_keys() -> Any:
    """The built-in statuses in a config written before the ``setup:`` keys
    existed (as hypergumbo's is): absent keys keep the old behaviour."""
    from hypergumbo_tracker.models import _parse_config_dict

    raw = _defaults_raw()
    del raw["setup"]
    return _parse_config_dict(raw)


def _defaults_with_setup(**keys: Any) -> Any:
    """The built-in defaults with ``setup:`` keys overridden."""
    from hypergumbo_tracker.models import _parse_config_dict

    raw = _defaults_raw()
    raw["setup"].update(keys)
    return _parse_config_dict(raw)


_ENGINEERING_RULES = ("structural_fix_protocol", "tdd_protocol", "coverage_requirement")


class TestEngineeringRuleConceptsOptIn:
    """hypergumbo's engineering rules are asked for only on opt-in (ruling D2)."""

    @staticmethod
    def _block_only(tmp_path: Path) -> None:
        block = f"{MANAGED_BLOCK_BEGIN}\n{MANAGED_BLOCK_CONTENT}\n{MANAGED_BLOCK_END}"
        (tmp_path / "AGENTS.md").write_text(f"# Doc\n\n{block}\n")

    def test_fresh_repo_is_not_asked_for_them(self, tmp_path: Path) -> None:
        root = tmp_path / ".agent"
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ):
            results = run_setup(root, repo_root=tmp_path)
        agents = next(r for r in results if r.name == "agents_md")
        text = "\n".join([agents.message, *agents.details])
        for name in _ENGINEERING_RULES:
            assert name not in text
        assert "still missing" not in agents.message

    def test_opted_in_repo_is_asked_as_before(self, tmp_path: Path) -> None:
        self._block_only(tmp_path)
        config = _defaults_with_setup(check_engineering_rules=True)
        result = _check_agents_md(tmp_path, config=config)
        assert result.status == "warn"
        assert result.message == "AGENTS.md: 3 tracker concept(s) missing"
        for name in _ENGINEERING_RULES:
            assert f"Missing concept '{name}'" in "\n".join(result.details)

    def test_absent_key_keeps_asking(self, tmp_path: Path) -> None:
        self._block_only(tmp_path)
        result = _check_agents_md(tmp_path, config=_config_without_setup_keys())
        assert result.message == "AGENTS.md: 3 tracker concept(s) missing"

    def test_opted_out_repo_reports_ok(self, tmp_path: Path) -> None:
        self._block_only(tmp_path)
        config = _defaults_with_setup(check_engineering_rules=False)
        result = _check_agents_md(tmp_path, config=config)
        assert result.status == "ok"

    @pytest.mark.parametrize("opt_in", [True, False])
    def test_usage_concepts_checked_either_way(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opt_in: bool,
    ) -> None:
        from hypergumbo_tracker import setup as setup_mod

        concepts = dict(setup_mod.TRACKER_CONCEPTS)
        concepts["usage_probe"] = {
            "description": "a tracker-usage concept no block states",
            "patterns": [r"zz-usage-probe-zz"],
            "suggestion": "Add the probe.",
        }
        monkeypatch.setattr(setup_mod, "TRACKER_CONCEPTS", concepts)
        self._block_only(tmp_path)
        config = _defaults_with_setup(check_engineering_rules=opt_in)
        result = _check_agents_md(tmp_path, config=config)
        assert "Missing concept 'usage_probe'" in "\n".join(result.details)


def _custom_status_config_dict() -> dict[str, Any]:
    """A config whose statuses share no name with the built-in ones."""
    return {
        "kinds": {"work_item": {"prefix": "WI"}},
        "statuses": ["open", "parked", "closed", "scrapped"],
        "stop_hook": {
            "blocking_statuses": ["open"],
            "resolved_statuses": ["closed", "scrapped"],
            "person_only_statuses": ["scrapped"],
        },
    }


class TestGeneratedTextNamesOnlyConfiguredStatuses:
    """The managed block and the policy template name only configured statuses.

    An agent obeying the generated AGENTS.md issues the statuses it names; a
    status the config does not define is rejected by the tracker.
    """

    def test_default_config(self, tmp_path: Path) -> None:
        from hypergumbo_tracker.models import _DEFAULT_CONFIG_RAW, _parse_config_dict

        result = _check_agents_md(tmp_path, with_policy_template=True)
        text = (tmp_path / "AGENTS.md").read_text()
        defaults = _parse_config_dict(_DEFAULT_CONFIG_RAW)
        assert _named_statuses(text) <= set(defaults.statuses)
        assert _named_statuses("\n".join(result.details)) <= set(defaults.statuses)
        for status in defaults.statuses:
            blocks = "Yes" if status in defaults.blocking_statuses else "No"
            assert f"| `{status}` | {blocks} |" in text
        assert "(`done`, `wont_do`)" in text
        assert "→ `todo_hard`" in text

    def test_custom_config(self, tmp_path: Path) -> None:
        from hypergumbo_tracker.models import _parse_config_dict

        config = _parse_config_dict(_custom_status_config_dict())
        result = _check_agents_md(
            tmp_path, with_policy_template=True, config=config,
        )
        text = (tmp_path / "AGENTS.md").read_text()
        assert _named_statuses(text) == set()
        assert _named_statuses("\n".join(result.details)) == set()
        assert "| `open` | Yes | Work on it before stopping |" in text
        assert "| `parked` | No | Not blocking |" in text
        assert "| `closed` | No | Resolved |" in text
        assert "| `scrapped` | No | Resolved (person only) |" in text
        # The human-only status is not offered to agents as a resolution.
        assert "(`closed`)" in text
        assert "--status closed" in text
        assert "Decision tree" not in text

    def test_no_resolved_status_drops_resolution_text(self, tmp_path: Path) -> None:
        from hypergumbo_tracker.models import _parse_config_dict

        raw = _custom_status_config_dict()
        raw["stop_hook"]["resolved_statuses"] = ["scrapped"]
        config = _parse_config_dict(raw)
        _check_agents_md(tmp_path, config=config)
        text = (tmp_path / "AGENTS.md").read_text()
        assert "Resolution Rationale" not in text
        assert "--status" not in text
        assert _named_statuses(text) == set()

    def test_deprecated_status_not_named(self, tmp_path: Path) -> None:
        """A status a kind deprecates is not recommended (``holding``)."""
        from hypergumbo_tracker.models import _parse_config_dict

        config = _parse_config_dict(make_test_config_dict())
        _check_agents_md(tmp_path, with_policy_template=True, config=config)
        text = (tmp_path / "AGENTS.md").read_text()
        assert "holding" not in _named_statuses(text)
        assert _named_statuses(text) <= set(config.statuses)
        assert "→ `violated` or `todo_hard`" in text
        assert "| `satisfied` | No | Holds, with positive evidence |" in text

    def test_run_setup_reads_the_repo_config(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(root, _custom_status_config_dict())
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ):
            run_setup(root, repo_root=tmp_path, with_policy_template=True)
        text = (tmp_path / "AGENTS.md").read_text()
        assert "| `parked` | No |" in text
        assert _named_statuses(text) == set()

    def test_run_setup_unloadable_config_uses_defaults(self, tmp_path: Path) -> None:
        """A config the loader rejects: the block follows the built-in defaults,
        and the config-validation check reports the error."""
        from hypergumbo_tracker.models import _DEFAULT_CONFIG_RAW

        root = _make_full_agent_dir(tmp_path)
        _write_config(root, {"statuses": []})
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ):
            results = run_setup(root, repo_root=tmp_path)
        text = (tmp_path / "AGENTS.md").read_text()
        assert _named_statuses(text) <= set(_DEFAULT_CONFIG_RAW["statuses"])
        validation = next(r for r in results if r.name == "config_validation")
        assert validation.status == "error"


# ---------------------------------------------------------------------------
# Check #18: Stop hook
# ---------------------------------------------------------------------------


class TestCheckStopHook:
    """Tests for _check_stop_hook (check #18)."""

    def test_no_repo(self) -> None:
        result = _check_stop_hook(None)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_no_hooks_dir(self, tmp_path: Path) -> None:
        result = _check_stop_hook(tmp_path)
        assert result.status == "warn"
        assert "no stop hook" in result.message.lower()

    def test_stop_hook_with_tracker(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / ".agent" / "hooks" / "pre-stop"
        hooks_dir.mkdir(parents=True)
        stop_script = hooks_dir / "stop.sh"
        stop_script.write_text("#!/bin/bash\nhtrac count-todos\nhtrac hash-todos\n")
        result = _check_stop_hook(tmp_path)
        assert result.status == "ok"

    def test_stop_hook_without_tracker(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / ".agent" / "hooks" / "pre-stop"
        hooks_dir.mkdir(parents=True)
        stop_script = hooks_dir / "stop.sh"
        stop_script.write_text("#!/bin/bash\necho 'no tracker'\n")
        result = _check_stop_hook(tmp_path)
        assert result.status == "warn"
        assert "does not reference" in result.message

    def test_tracker_commands_in_sourced_file(self, tmp_path: Path) -> None:
        """Commands in a sibling file (e.g. stop_logic.sh) should be found."""
        hooks_dir = tmp_path / ".agent" / "hooks"
        vendor_dir = hooks_dir / "claude-code"
        vendor_dir.mkdir(parents=True)
        shared_dir = hooks_dir / "_shared"
        shared_dir.mkdir(parents=True)
        # Vendor stop.sh sources shared logic but has no tracker commands
        (vendor_dir / "stop.sh").write_text(
            '#!/bin/bash\nsource "$DIR/../_shared/stop_logic.sh"\n'
        )
        # Shared stop_logic.sh has the actual tracker commands
        (shared_dir / "stop_logic.sh").write_text(
            '#!/bin/bash\nscripts/tracker count-todos\nscripts/tracker hash-todos\n'
        )
        result = _check_stop_hook(tmp_path)
        assert result.status == "ok"

    def test_githooks_stop(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / ".githooks"
        hooks_dir.mkdir()
        stop_script = hooks_dir / "stop.sh"
        stop_script.write_text("#!/bin/bash\nhtrac guidance\n")
        result = _check_stop_hook(tmp_path)
        assert result.status == "ok"

    def test_unreadable_stop_hook(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / ".agent" / "hooks" / "pre-stop"
        hooks_dir.mkdir(parents=True)
        stop_script = hooks_dir / "stop.sh"
        stop_script.write_text("content")

        orig_read_text = Path.read_text

        def patched_read_text(self_path, *a, **kw):
            if self_path == stop_script:
                raise OSError("permission denied")
            return orig_read_text(self_path, *a, **kw)

        with patch.object(Path, "read_text", patched_read_text):
            result = _check_stop_hook(tmp_path)
        assert result.status == "warn"
        assert "no stop hook" in result.message.lower()


# ---------------------------------------------------------------------------
# Check #19: Pre-commit hook
# ---------------------------------------------------------------------------


class TestCheckPrecommitHook:
    """Tests for _check_precommit_hook (check #19)."""

    def test_no_repo(self) -> None:
        result = _check_precommit_hook(None)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_no_hook(self, tmp_path: Path) -> None:
        result = _check_precommit_hook(tmp_path)
        assert result.status == "warn"
        assert "no pre-commit hook" in result.message.lower()

    def test_hook_with_tracker_validate(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / ".githooks"
        hooks_dir.mkdir()
        hook = hooks_dir / "pre-commit"
        hook.write_text("#!/bin/bash\nhtrac tracker validate || exit 1\n")
        result = _check_precommit_hook(tmp_path)
        assert result.status == "ok"

    def test_hook_without_tracker_validate(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / ".githooks"
        hooks_dir.mkdir()
        hook = hooks_dir / "pre-commit"
        hook.write_text("#!/bin/bash\nrun-tests\n")
        result = _check_precommit_hook(tmp_path)
        assert result.status == "warn"
        assert "does not reference" in result.message

    def test_git_hooks_dir(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / ".git" / "hooks"
        hooks_dir.mkdir(parents=True)
        hook = hooks_dir / "pre-commit"
        hook.write_text("#!/bin/bash\nhtrac tracker validate\n")
        result = _check_precommit_hook(tmp_path)
        assert result.status == "ok"

    def test_githooks_preferred(self, tmp_path: Path) -> None:
        # .githooks has the hook, .git/hooks doesn't
        hooks_dir = tmp_path / ".githooks"
        hooks_dir.mkdir()
        hook = hooks_dir / "pre-commit"
        hook.write_text("#!/bin/bash\ntracker validate\n")
        result = _check_precommit_hook(tmp_path)
        assert result.status == "ok"

    def test_unreadable_precommit_hook(self, tmp_path: Path) -> None:
        hooks_dir = tmp_path / ".githooks"
        hooks_dir.mkdir()
        hook = hooks_dir / "pre-commit"
        hook.write_text("content")

        orig_read_text = Path.read_text

        def patched_read_text(self_path, *a, **kw):
            if self_path == hook:
                raise OSError("permission denied")
            return orig_read_text(self_path, *a, **kw)

        with patch.object(Path, "read_text", patched_read_text):
            result = _check_precommit_hook(tmp_path)
        # Falls through to "no hook found" since all hooks are unreadable
        assert result.status == "warn"


# ---------------------------------------------------------------------------
# Check #19b: Hooks path
# ---------------------------------------------------------------------------


class TestCheckHooksPath:
    """Tests for _check_hooks_path (check #19b)."""

    def test_no_repo(self) -> None:
        result = _check_hooks_path(None)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_no_githooks_dir(self, tmp_path: Path) -> None:
        result = _check_hooks_path(tmp_path)
        assert result.status == "ok"
        assert "N/A" in result.message

    def test_already_configured(self, tmp_path: Path) -> None:
        (tmp_path / ".githooks").mkdir()
        with patch(
            "hypergumbo_tracker.setup.subprocess.run",
            return_value=MagicMock(stdout=".githooks\n", returncode=0),
        ):
            result = _check_hooks_path(tmp_path)
        assert result.status == "ok"
        assert ".githooks" in result.message

    def test_auto_fixed(self, tmp_path: Path) -> None:
        (tmp_path / ".githooks").mkdir()
        # First call: get current (empty), second call: set it
        call_count = {"n": 0}

        def mock_run(*args, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return MagicMock(stdout="\n", returncode=1)  # Not set
            return MagicMock(returncode=0)  # Set succeeded

        with patch("hypergumbo_tracker.setup.subprocess.run", side_effect=mock_run):
            result = _check_hooks_path(tmp_path)
        assert result.status == "fixed"

    def test_auto_fix_fails(self, tmp_path: Path) -> None:
        (tmp_path / ".githooks").mkdir()

        def mock_run(*args, **kwargs):
            return MagicMock(stdout="\n", returncode=1)

        with patch("hypergumbo_tracker.setup.subprocess.run", side_effect=mock_run):
            result = _check_hooks_path(tmp_path)
        assert result.status == "warn"
        assert "git config" in str(result.details)

    def test_subprocess_oserror(self, tmp_path: Path) -> None:
        (tmp_path / ".githooks").mkdir()
        with patch(
            "hypergumbo_tracker.setup.subprocess.run",
            side_effect=OSError("git not found"),
        ):
            result = _check_hooks_path(tmp_path)
        assert result.status == "warn"

    def test_subprocess_timeout(self, tmp_path: Path) -> None:
        (tmp_path / ".githooks").mkdir()
        with patch(
            "hypergumbo_tracker.setup.subprocess.run",
            side_effect=subprocess.TimeoutExpired("git", 5),
        ):
            result = _check_hooks_path(tmp_path)
        assert result.status == "warn"

    def test_auto_fix_oserror(self, tmp_path: Path) -> None:
        """OSError during the fix subprocess call is caught gracefully."""
        (tmp_path / ".githooks").mkdir()
        call_count = {"n": 0}

        def mock_run(*args, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                return MagicMock(stdout="\n", returncode=1)  # Not set
            raise OSError("permission denied")  # Fix fails

        with patch("hypergumbo_tracker.setup.subprocess.run", side_effect=mock_run):
            result = _check_hooks_path(tmp_path)
        assert result.status == "warn"
        assert "git config" in str(result.details)


# ---------------------------------------------------------------------------
# Check #20: Autonomous mode consistency
# ---------------------------------------------------------------------------


class TestCheckAutonomousMode:
    """Tests for _check_autonomous_mode (check #20)."""

    def test_no_repo(self) -> None:
        result = _check_autonomous_mode(None)
        assert result.status == "ok"
        assert "skipped" in result.message

    def test_no_autonomous_mode_file(self, tmp_path: Path) -> None:
        (tmp_path / ".agent").mkdir()
        result = _check_autonomous_mode(tmp_path)
        assert result.status == "ok"
        assert "not configured" in result.message.lower()

    def test_off_mode_no_sentinel(self, tmp_path: Path) -> None:
        (tmp_path / "AUTONOMOUS_MODE.txt").write_text("OFF\n")
        (tmp_path / ".agent").mkdir()
        result = _check_autonomous_mode(tmp_path)
        assert result.status == "ok"

    def test_off_mode_with_sentinel(self, tmp_path: Path) -> None:
        """OFF mode but LOOP sentinel present — inconsistent."""
        (tmp_path / "AUTONOMOUS_MODE.txt").write_text("OFF\n")
        agent_dir = tmp_path / ".agent"
        agent_dir.mkdir()
        (agent_dir / "LOOP").write_text("")
        result = _check_autonomous_mode(tmp_path)
        assert result.status == "warn"
        assert "LOOP" in result.message or "inconsistent" in result.message.lower()

    def test_broad_mode_with_sentinel(self, tmp_path: Path) -> None:
        (tmp_path / "AUTONOMOUS_MODE.txt").write_text("BROAD\n")
        agent_dir = tmp_path / ".agent"
        agent_dir.mkdir()
        (agent_dir / "LOOP").write_text("")
        result = _check_autonomous_mode(tmp_path)
        assert result.status == "ok"
        assert "BROAD" in result.message

    def test_deep_mode_without_sentinel(self, tmp_path: Path) -> None:
        """DEEP mode but no LOOP sentinel — agent won't actually loop."""
        (tmp_path / "AUTONOMOUS_MODE.txt").write_text("DEEP\n")
        (tmp_path / ".agent").mkdir()
        result = _check_autonomous_mode(tmp_path)
        assert result.status == "warn"
        assert "LOOP" in result.message or "sentinel" in result.message.lower()

    def test_true_mode_treated_as_broad(self, tmp_path: Path) -> None:
        (tmp_path / "AUTONOMOUS_MODE.txt").write_text("TRUE\n")
        agent_dir = tmp_path / ".agent"
        agent_dir.mkdir()
        (agent_dir / "LOOP").write_text("")
        result = _check_autonomous_mode(tmp_path)
        assert result.status == "ok"

    def test_unknown_mode_value(self, tmp_path: Path) -> None:
        (tmp_path / "AUTONOMOUS_MODE.txt").write_text("YOLO\n")
        (tmp_path / ".agent").mkdir()
        result = _check_autonomous_mode(tmp_path)
        assert result.status == "warn"
        assert "unrecognized" in result.message.lower() or "YOLO" in result.message


# ---------------------------------------------------------------------------
# Check #21: Reflection state
# ---------------------------------------------------------------------------


#: A config without ``paths.state_dir``: the original ~/hypergumbo_lab_notebook layout.
_ORIGINAL_LAYOUT = make_test_config()


class TestCheckReflectionState:
    """Tests for _check_reflection_state (check #21), original layout."""

    def test_no_repo(self) -> None:
        result = _check_reflection_state(None, _ORIGINAL_LAYOUT)
        assert result.status == "ok"
        assert "skipped" in result.message

    def _write_state(self, tmp_path: Path, content: str) -> None:
        """Write state to the canonical stop_hook_state.json location."""
        gl_dir = tmp_path / "hypergumbo_lab_notebook" / "guidance_log"
        gl_dir.mkdir(parents=True, exist_ok=True)
        (gl_dir / "stop_hook_state.json").write_text(content)

    def test_no_state_file(self, tmp_path: Path) -> None:
        (tmp_path / ".agent").mkdir()
        with patch("hypergumbo_tracker.setup.Path.home", return_value=tmp_path):
            result = _check_reflection_state(tmp_path, _ORIGINAL_LAYOUT)
        assert result.status == "ok"
        assert "no reflection state" in result.message.lower()

    def test_valid_recent_state(self, tmp_path: Path) -> None:
        """A valid state file with a recent timestamp should be ok."""
        from datetime import datetime, timezone

        (tmp_path / ".agent").mkdir()
        now = datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        state = {
            "last_completed_utc": now,
            "current_branch": "dev",
        }
        self._write_state(tmp_path, json.dumps(state))
        with patch("hypergumbo_tracker.setup.Path.home", return_value=tmp_path):
            result = _check_reflection_state(tmp_path, _ORIGINAL_LAYOUT)
        assert result.status == "ok"

    def test_stale_state(self, tmp_path: Path) -> None:
        """A state file > 7 days old should warn."""
        (tmp_path / ".agent").mkdir()
        state = {
            "last_completed_utc": "2020-01-01T00:00:00Z",
            "current_branch": "dev",
        }
        self._write_state(tmp_path, json.dumps(state))
        with patch("hypergumbo_tracker.setup.Path.home", return_value=tmp_path):
            result = _check_reflection_state(tmp_path, _ORIGINAL_LAYOUT)
        assert result.status == "warn"
        assert "stale" in result.message.lower()

    def test_unparseable_json(self, tmp_path: Path) -> None:
        (tmp_path / ".agent").mkdir()
        self._write_state(tmp_path, "not json{{{")
        with patch("hypergumbo_tracker.setup.Path.home", return_value=tmp_path):
            result = _check_reflection_state(tmp_path, _ORIGINAL_LAYOUT)
        assert result.status == "warn"
        assert "parse" in result.message.lower() or "invalid" in result.message.lower()

    def test_non_dict_json(self, tmp_path: Path) -> None:
        """JSON file that parses but isn't an object (e.g., a list)."""
        (tmp_path / ".agent").mkdir()
        self._write_state(tmp_path, "[1, 2, 3]")
        with patch("hypergumbo_tracker.setup.Path.home", return_value=tmp_path):
            result = _check_reflection_state(tmp_path, _ORIGINAL_LAYOUT)
        assert result.status == "warn"
        assert "not a json object" in result.message.lower()

    def test_missing_required_keys(self, tmp_path: Path) -> None:
        (tmp_path / ".agent").mkdir()
        state = {"current_branch": "dev"}  # missing last_completed_utc
        self._write_state(tmp_path, json.dumps(state))
        with patch("hypergumbo_tracker.setup.Path.home", return_value=tmp_path):
            result = _check_reflection_state(tmp_path, _ORIGINAL_LAYOUT)
        assert result.status == "warn"
        assert "last_completed_utc" in result.message

    def test_missing_current_branch(self, tmp_path: Path) -> None:
        """current_branch is a required key in the stop_hook_state.json schema."""
        from datetime import datetime, timezone

        (tmp_path / ".agent").mkdir()
        now = datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        state = {"last_completed_utc": now}  # missing current_branch
        self._write_state(tmp_path, json.dumps(state))
        with patch("hypergumbo_tracker.setup.Path.home", return_value=tmp_path):
            result = _check_reflection_state(tmp_path, _ORIGINAL_LAYOUT)
        assert result.status == "warn"
        assert "current_branch" in result.message

    def test_permission_denied(self, tmp_path: Path) -> None:
        """OSError when reading state file should degrade gracefully."""
        (tmp_path / ".agent").mkdir()
        self._write_state(tmp_path, '{"current_branch": "dev"}')
        with patch("hypergumbo_tracker.setup.Path.home", return_value=tmp_path):
            with patch("pathlib.Path.read_text", side_effect=PermissionError("Permission denied")):
                result = _check_reflection_state(tmp_path, _ORIGINAL_LAYOUT)
        assert result.status == "warn"
        assert "permission" in result.message.lower()

    def test_unparseable_timestamp(self, tmp_path: Path) -> None:
        (tmp_path / ".agent").mkdir()
        state = {
            "last_completed_utc": "not-a-date",
            "current_branch": "dev",
        }
        self._write_state(tmp_path, json.dumps(state))
        with patch("hypergumbo_tracker.setup.Path.home", return_value=tmp_path):
            result = _check_reflection_state(tmp_path, _ORIGINAL_LAYOUT)
        assert result.status == "warn"
        assert "timestamp" in result.message.lower() or "parse" in result.message.lower()


# ---------------------------------------------------------------------------
# run_setup orchestration
# ---------------------------------------------------------------------------


class TestRunSetup:
    """Tests for run_setup top-level orchestrator."""

    def test_fresh_directory(self, tmp_path: Path) -> None:
        root = tmp_path / ".agent"
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ):
            results = run_setup(root)
        # Should have one result per check (28 total, including sync
        # prerequisites, hooks_path, recovery_hooks, the host-protected-config
        # check and the install-provenance check)
        assert len(results) == 28
        # Directory structure should be fixed
        dir_result = next(r for r in results if r.name == "directory_structure")
        assert dir_result.status == "fixed"

    def test_idempotent(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        _write_config(root)
        # Set config to 0444 so permissions check passes
        (root / "tracker" / "config.yaml").chmod(0o444)
        _write_config_template(root)

        # Add all gitattributes and gitignore
        for ops_dir in [
            root / "tracker" / ".ops",
            root / "tracker-workspace" / ".ops",
        ]:
            (ops_dir / ".gitattributes").write_text(
                "*.ops merge=union\n*.ops diff=tracker\n"
            )
        (root / "tracker" / ".gitignore").write_text("config.yaml\n")
        (root / "tracker-workspace" / "stealth" / ".gitignore").write_text("*.ops\n")

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = "textconv\n"

        with (
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "alice"),
            ),
            patch(
                "hypergumbo_tracker.setup.subprocess.run", return_value=mock_result
            ),
        ):
            results = run_setup(root)

        # All checks should be ok (or warn for agentic checks if no repo context)
        statuses = [r.status for r in results]
        assert "fixed" not in statuses
        assert "error" not in statuses

    def test_explicit_repo_root(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        repo = tmp_path / "my-repo"
        repo.mkdir()
        with patch(
            "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice")
        ):
            results = run_setup(root, repo_root=repo)
        # The repo_root should be used for agentic checks
        wrapper = next(r for r in results if r.name == "tracker_wrapper")
        # wrapper checks for scripts/tracker in repo_root
        assert wrapper.name == "tracker_wrapper"


# ---------------------------------------------------------------------------
# format_results and results_to_json
# ---------------------------------------------------------------------------


class TestFormatResults:
    """Tests for output formatting functions."""

    def test_all_ok(self) -> None:
        results = [
            CheckResult(name="a", status="ok", message="All good"),
            CheckResult(name="b", status="ok", message="Fine"),
        ]
        text, exit_code = format_results(results)
        assert exit_code == 0
        assert "All checks passed" in text
        assert "[ok]" in text

    def test_with_errors(self) -> None:
        results = [
            CheckResult(name="a", status="ok", message="Good"),
            CheckResult(name="b", status="error", message="Bad", details=["fix it"]),
        ]
        text, exit_code = format_results(results)
        assert exit_code == 1
        assert "1 error" in text
        assert "[error]" in text
        assert "fix it" in text

    def test_with_fixed_and_warnings(self) -> None:
        results = [
            CheckResult(name="a", status="fixed", message="Fixed it"),
            CheckResult(name="b", status="warn", message="Watch out"),
        ]
        text, exit_code = format_results(results)
        assert exit_code == 0
        assert "1 fixed" in text
        assert "1 warning" in text

    def test_multiple_warnings_plural(self) -> None:
        results = [
            CheckResult(name="a", status="warn", message="W1"),
            CheckResult(name="b", status="warn", message="W2"),
        ]
        text, exit_code = format_results(results)
        assert "2 warnings" in text

    def test_results_to_json(self) -> None:
        results = [
            CheckResult(name="a", status="ok", message="Good"),
            CheckResult(
                name="b", status="error", message="Bad", details=["detail1"]
            ),
        ]
        data = results_to_json(results)
        assert data["summary"]["ok"] == 1
        assert data["summary"]["error"] == 1
        assert len(data["checks"]) == 2
        assert data["checks"][1]["details"] == ["detail1"]


# ---------------------------------------------------------------------------
# CLI integration (_cmd_setup)
# ---------------------------------------------------------------------------


class TestCmdSetup:
    """Tests for the setup CLI command integration."""

    def test_setup_text_output(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        root = tmp_path / ".agent"
        with (
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "alice"),
            ),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(["--tracker-root", str(root.parent), "setup", "--root", str(root)])
        assert exc_info.value.code == EXIT_SUCCESS
        captured = capsys.readouterr()
        assert "Setup complete" in captured.out

    def test_setup_json_output(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        root = tmp_path / ".agent"
        with (
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "alice"),
            ),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(["--json", "setup", "--root", str(root)])
        assert exc_info.value.code == EXIT_SUCCESS
        captured = capsys.readouterr()
        data = json.loads(captured.out)
        assert "checks" in data
        assert "summary" in data

    def test_setup_auto_detect_root(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        # When no root specified and no existing tracker, falls back to cwd/.agent
        with (
            patch("hypergumbo_tracker.cli.Path.cwd", return_value=tmp_path),
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "alice"),
            ),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(["setup"])
        assert exc_info.value.code == EXIT_SUCCESS

    @pytest.mark.parametrize("as_json", [False, True])
    def test_setup_before_init_says_what_it_creates(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], as_json: bool,
    ) -> None:
        """No .agent/ anywhere above: setup creates one and says so, and does
        not tell the user to run init first (which it then would not need)."""
        repo = tmp_path / "fresh"
        repo.mkdir()
        argv = (["--json"] if as_json else []) + ["setup"]
        with (
            patch("hypergumbo_tracker.cli.Path.cwd", return_value=repo),
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "alice"),
            ),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(argv)
        assert exc_info.value.code == EXIT_SUCCESS
        captured = capsys.readouterr()
        said = captured.err if as_json else captured.out
        assert "Run 'init' first" not in captured.out + captured.err
        assert f"creating the tracker in {repo / '.agent'}" in said
        assert (repo / ".agent" / "tracker" / ".ops").is_dir()
        if as_json:
            json.loads(captured.out)

    def test_setup_with_errors_exit_code_1(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        root = tmp_path / ".agent"
        root.mkdir()
        # Make a config that will fail validation
        (root / "tracker" / ".ops").mkdir(parents=True)
        (root / "tracker-workspace" / ".ops").mkdir(parents=True)
        (root / "tracker-workspace" / "stealth").mkdir(parents=True)
        (root / "tracker" / "config.yaml").write_text(
            yaml.dump({"statuses": []})
        )

        with (
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "alice"),
            ),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(["setup", "--root", str(root)])
        assert exc_info.value.code == EXIT_USER_ERROR

    def test_setup_existing_tracker_root(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Create an existing tracker at a known location, then use auto-detect
        root = tmp_path / ".agent"
        (root / "tracker" / ".ops").mkdir(parents=True)
        (root / "tracker-workspace" / ".ops").mkdir(parents=True)
        (root / "tracker-workspace" / "stealth").mkdir(parents=True)

        with (
            patch("hypergumbo_tracker.cli._locate_tracker_root", return_value=root),
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "alice"),
            ),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(["setup"])
        assert exc_info.value.code == EXIT_SUCCESS

    def test_agent_prompt_decline(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Agent user declines to continue — prints human shim."""
        root = tmp_path / ".agent"
        mock_stdin = MagicMock()
        mock_stdin.isatty.return_value = True
        with (
            patch(
                "hypergumbo_tracker.cli.resolve_actor",
                return_value=("agent", "myproject_agent"),
            ),
            patch.object(sys, "stdin", mock_stdin),
            patch("builtins.input", return_value="n"),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(["setup", "--root", str(root)])
        assert exc_info.value.code == EXIT_SUCCESS
        captured = capsys.readouterr()
        # Shim is printed with copy-paste commands
        assert "htrac setup" in captured.out
        assert f"htrac --tracker-root {root} tui" in captured.out

    def test_agent_prompt_accept(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Agent user confirms continue — runs setup."""
        root = tmp_path / ".agent"
        mock_stdin = MagicMock()
        mock_stdin.isatty.return_value = True
        with (
            patch(
                "hypergumbo_tracker.cli.resolve_actor",
                return_value=("agent", "myproject_agent"),
            ),
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("agent", "myproject_agent"),
            ),
            patch.object(sys, "stdin", mock_stdin),
            patch("builtins.input", return_value="y"),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(["setup", "--root", str(root)])
        assert exc_info.value.code == EXIT_SUCCESS
        captured = capsys.readouterr()
        assert "Setup complete" in captured.out

    def test_agent_no_prompt_in_json_mode(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Agent user in JSON mode — no prompt, just runs."""
        root = tmp_path / ".agent"
        with (
            patch(
                "hypergumbo_tracker.cli.resolve_actor",
                return_value=("agent", "myproject_agent"),
            ),
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("agent", "myproject_agent"),
            ),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(["--json", "setup", "--root", str(root)])
        assert exc_info.value.code == EXIT_SUCCESS

    def test_agent_prompt_eof(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """EOFError on agent prompt — prints human shim."""
        root = tmp_path / ".agent"
        mock_stdin = MagicMock()
        mock_stdin.isatty.return_value = True
        with (
            patch(
                "hypergumbo_tracker.cli.resolve_actor",
                return_value=("agent", "myproject_agent"),
            ),
            patch.object(sys, "stdin", mock_stdin),
            patch("builtins.input", side_effect=EOFError),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(["setup", "--root", str(root)])
        assert exc_info.value.code == EXIT_SUCCESS
        captured = capsys.readouterr()
        assert "htrac setup" in captured.out

    def test_error_override_decline(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Setup has errors, user declines to continue."""
        root = tmp_path / ".agent"
        root.mkdir()
        (root / "tracker" / ".ops").mkdir(parents=True)
        (root / "tracker-workspace" / ".ops").mkdir(parents=True)
        (root / "tracker-workspace" / "stealth").mkdir(parents=True)
        # Invalid config triggers a validation error
        (root / "tracker" / "config.yaml").write_text(
            yaml.dump({"statuses": []})
        )
        mock_stdin = MagicMock()
        mock_stdin.isatty.return_value = True
        with (
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "alice"),
            ),
            patch(
                "hypergumbo_tracker.cli.resolve_actor",
                return_value=("human", "alice"),
            ),
            patch.object(sys, "stdin", mock_stdin),
            patch("builtins.input", return_value="n"),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(["setup", "--root", str(root)])
        assert exc_info.value.code == EXIT_USER_ERROR
        captured = capsys.readouterr()
        assert "error(s) found" in captured.out

    def test_error_override_eof(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """EOFError on error override prompt — treats as decline."""
        root = tmp_path / ".agent"
        root.mkdir()
        (root / "tracker" / ".ops").mkdir(parents=True)
        (root / "tracker-workspace" / ".ops").mkdir(parents=True)
        (root / "tracker-workspace" / "stealth").mkdir(parents=True)
        (root / "tracker" / "config.yaml").write_text(
            yaml.dump({"statuses": []})
        )
        mock_stdin = MagicMock()
        mock_stdin.isatty.return_value = True
        with (
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "alice"),
            ),
            patch(
                "hypergumbo_tracker.cli.resolve_actor",
                return_value=("human", "alice"),
            ),
            patch.object(sys, "stdin", mock_stdin),
            patch("builtins.input", side_effect=EOFError),
            pytest.raises(SystemExit) as exc_info,
        ):
            main(["setup", "--root", str(root)])
        assert exc_info.value.code == EXIT_USER_ERROR


# ---------------------------------------------------------------------------
# Human shim generation
# ---------------------------------------------------------------------------


class TestGenerateHumanShim:
    """Tests for generate_human_shim() — copy-paste command block."""

    def test_basic_shim(self, tmp_path: Path) -> None:
        """Minimal shim with no venv and no shared group."""
        root = tmp_path / ".agent"
        (root / "tracker" / ".ops").mkdir(parents=True)
        shim = generate_human_shim(root)
        assert f"cd {tmp_path}" in shim
        assert "htrac setup" in shim
        assert f"{_HUMAN_HTRAC} --tracker-root {root} tui" in shim

    def test_shim_never_points_the_human_at_a_venv_in_the_checkout(
        self, tmp_path: Path
    ) -> None:
        """The shim never emits ``source <venv>/bin/activate`` for any venv.

        A repo-local venv is the AGENT's: telling the human to activate it
        hands agent-writable code the authority the two-account split exists
        to withhold. The shim installs and invokes the human's own copy
        instead (history: INV-hivog).
        """
        root = tmp_path / ".agent"
        (root / "tracker" / ".ops").mkdir(parents=True)
        for venv in (tmp_path / ".venv" / "bin", tmp_path / "venv" / "bin"):
            venv.mkdir(parents=True)
            (venv / "activate").write_text("")
        env_venv = tmp_path / "my_env"
        (env_venv / "bin").mkdir(parents=True)
        (env_venv / "bin" / "activate").write_text("")

        with patch.dict(os.environ, {"VIRTUAL_ENV": str(env_venv)}):
            shim = generate_human_shim(root)

        assert "source " not in shim
        assert str(tmp_path / ".venv") not in shim
        assert str(tmp_path / "venv") not in shim
        assert str(env_venv) not in shim

    def test_shim_prints_a_human_owned_non_editable_install(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / ".agent"
        (root / "tracker" / ".ops").mkdir(parents=True)
        shim = generate_human_shim(root)
        assert "~/.local/share/hypergumbo-tracker" in shim
        assert "python3 -m venv ~/.local/share/hypergumbo-tracker" in shim
        # Every invocation is an absolute path into the human's own copy.
        for line in shim.splitlines():
            if "htrac " in line and not line.lstrip().startswith("#"):
                assert "~/.local/share/hypergumbo-tracker/bin/htrac" in line or line.startswith(
                    _HUMAN_HTRAC), line

    def test_shim_with_shared_group(self, tmp_path: Path) -> None:
        """Shim includes group fix commands when shared group is detected."""
        root = tmp_path / ".agent"
        ops_dir = root / "tracker" / ".ops"
        ops_dir.mkdir(parents=True)
        # Mock the group detection — set .ops dir to a non-primary gid
        with (
            patch("hypergumbo_tracker.setup.pwd.getpwuid") as mock_pwd,
            patch("hypergumbo_tracker.setup.grp.getgrgid") as mock_grp,
        ):
            mock_pwd.return_value = MagicMock(pw_gid=1000)
            mock_grp.return_value = MagicMock(gr_name="project-dev")
            # Make the .ops dir appear to have a different gid
            real_stat = os.stat(ops_dir)
            mock_stat = MagicMock()
            mock_stat.st_gid = 9999  # Different from primary gid (1000)
            mock_stat.st_mode = real_stat.st_mode
            with patch.object(Path, "stat", return_value=mock_stat):
                shim = generate_human_shim(root)
        assert "sudo chgrp -R project-dev" in shim
        assert "sudo chmod -R g+rws" in shim
        assert "newgrp project-dev" in shim

    def test_shim_unknown_group(self, tmp_path: Path) -> None:
        """Shim omits group commands when gid lookup fails."""
        root = tmp_path / ".agent"
        ops_dir = root / "tracker" / ".ops"
        ops_dir.mkdir(parents=True)
        with (
            patch("hypergumbo_tracker.setup.pwd.getpwuid") as mock_pwd,
            patch("hypergumbo_tracker.setup.grp.getgrgid", side_effect=KeyError),
        ):
            mock_pwd.return_value = MagicMock(pw_gid=1000)
            real_stat = os.stat(ops_dir)
            mock_stat = MagicMock()
            mock_stat.st_gid = 9999
            mock_stat.st_mode = real_stat.st_mode
            with patch.object(Path, "stat", return_value=mock_stat):
                shim = generate_human_shim(root)
        assert "chgrp" not in shim
        assert "newgrp" not in shim

    def test_shim_traversal_needed(self, tmp_path: Path) -> None:
        """Shim includes chmod o+rx when repo is under agent's home."""
        root = tmp_path / ".agent"
        (root / "tracker" / ".ops").mkdir(parents=True)
        home_dir = tmp_path  # Pretend this is home
        with patch("hypergumbo_tracker.setup.Path.home", return_value=home_dir):
            shim = generate_human_shim(root)
        assert f"sudo chmod o+rx {home_dir}" in shim

    def test_shim_no_traversal_when_not_under_home(self, tmp_path: Path) -> None:
        """No chmod o+rx when repo is not under agent's home."""
        root = tmp_path / ".agent"
        (root / "tracker" / ".ops").mkdir(parents=True)
        fake_home = Path("/some/other/path")
        with patch("hypergumbo_tracker.setup.Path.home", return_value=fake_home):
            shim = generate_human_shim(root)
        assert "chmod o+rx" not in shim

    def test_shim_tui_shortcut(self, tmp_path: Path) -> None:
        """The TUI line is the human's own htrac, with the tracker named."""
        root = tmp_path / ".agent"
        (root / "tracker" / ".ops").mkdir(parents=True)
        home_dir = tmp_path
        with patch("hypergumbo_tracker.setup.Path.home", return_value=home_dir):
            shim = generate_human_shim(root)
        tui_line = next(l for l in shim.splitlines() if l.endswith(" tui"))
        assert tui_line == f"{_HUMAN_HTRAC} --tracker-root {root} tui"

    def test_shim_no_ops_dirs(self, tmp_path: Path) -> None:
        """Shim works even when no .ops directories exist yet."""
        root = tmp_path / ".agent"
        root.mkdir()
        shim = generate_human_shim(root)
        assert "htrac setup" in shim
        assert f"{_HUMAN_HTRAC} --tracker-root {root} tui" in shim

    def test_shim_with_git_root(self, tmp_path: Path) -> None:
        """Shim uses the git root when a .git directory exists."""
        repo = tmp_path / "myrepo"
        (repo / ".git").mkdir(parents=True)
        root = repo / ".agent"
        (root / "tracker" / ".ops").mkdir(parents=True)
        shim = generate_human_shim(root)
        assert f"cd {repo}" in shim

    def test_shim_includes_git_dir_perms(self, tmp_path: Path) -> None:
        """Shim includes .git/ permission fix commands when shared group detected."""
        repo = tmp_path / "myrepo"
        git_dir = repo / ".git"
        git_dir.mkdir(parents=True)
        root = repo / ".agent"
        ops_dir = root / "tracker" / ".ops"
        ops_dir.mkdir(parents=True)

        with (
            patch("hypergumbo_tracker.setup.pwd.getpwuid") as mock_pwd,
            patch("hypergumbo_tracker.setup.grp.getgrgid") as mock_grp,
        ):
            mock_pwd.return_value = MagicMock(pw_gid=1000)
            mock_grp.return_value = MagicMock(gr_name="project-dev")
            real_stat = os.stat(ops_dir)
            mock_stat = MagicMock()
            mock_stat.st_gid = 9999
            mock_stat.st_mode = real_stat.st_mode
            with patch.object(Path, "stat", return_value=mock_stat):
                shim = generate_human_shim(root)
        assert f"sudo chgrp -R project-dev {git_dir}" in shim
        assert f"sudo chmod -R g+w {git_dir}" in shim
        assert f"sudo find {git_dir} -type d -exec chmod g+s" in shim

    def test_shim_no_git_dir_perms_without_git(self, tmp_path: Path) -> None:
        """No .git/ perm commands when .git/ doesn't exist."""
        # Put root in a subdir where no .git/ directory exists
        project = tmp_path / "no_git_project"
        project.mkdir()
        root = project / ".agent"
        ops_dir = root / "tracker" / ".ops"
        ops_dir.mkdir(parents=True)

        original_stat = Path.stat

        def stat_for_ops_only(self, *args, **kwargs):
            """Return mock stat only for .ops dirs; real stat elsewhere."""
            if str(self) == str(ops_dir):
                mock_st = MagicMock()
                mock_st.st_gid = 9999
                mock_st.st_mode = original_stat(self).st_mode
                return mock_st
            return original_stat(self, *args, **kwargs)

        with (
            patch("hypergumbo_tracker.setup.pwd.getpwuid") as mock_pwd,
            patch("hypergumbo_tracker.setup.grp.getgrgid") as mock_grp,
            patch.object(Path, "stat", stat_for_ops_only),
        ):
            mock_pwd.return_value = MagicMock(pw_gid=1000)
            mock_grp.return_value = MagicMock(gr_name="project-dev")
            shim = generate_human_shim(root)
        # Has tracker perms but not .git/ perms
        assert "sudo chgrp -R project-dev" in shim
        assert "chmod -R g+w" not in shim  # No .git/ specific command


# ---------------------------------------------------------------------------
# Edge cases and constants
# ---------------------------------------------------------------------------


class TestTrackerConcepts:
    """Tests for TRACKER_CONCEPTS constant structure."""

    def test_all_concepts_have_required_keys(self) -> None:
        for name, concept in TRACKER_CONCEPTS.items():
            assert "description" in concept, f"{name} missing description"
            assert "patterns" in concept, f"{name} missing patterns"
            assert "suggestion" in concept, f"{name} missing suggestion"
            assert len(concept["patterns"]) > 0, f"{name} has no patterns"

    def test_patterns_are_valid_regex(self) -> None:
        import re

        for name, concept in TRACKER_CONCEPTS.items():
            for pattern in concept["patterns"]:
                try:
                    re.compile(pattern, re.IGNORECASE)
                except re.error as e:
                    pytest.fail(f"{name} pattern {pattern!r} invalid: {e}")


class TestCheckResultDataclass:
    """Tests for CheckResult dataclass."""

    def test_defaults(self) -> None:
        r = CheckResult(name="test", status="ok", message="msg")
        assert r.details == []

    def test_with_details(self) -> None:
        r = CheckResult(name="test", status="ok", message="msg", details=["d1"])
        assert r.details == ["d1"]


# ---------------------------------------------------------------------------
# Two-user wiring: the checks that gate on a shared group, and the ones that
# must follow the host-protected config rather than the in-repo decoy.
# ---------------------------------------------------------------------------


def _git_repo_with_agent_dir(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / ".agent" / "tracker" / ".ops").mkdir(parents=True)
    (repo / ".agent" / "tracker-workspace" / ".ops").mkdir(parents=True)
    (repo / ".agent" / "tracker-workspace" / "stealth").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    return repo


def _opt_in(monkeypatch, tmp_path: Path, repo: Path, raw: dict[str, Any]) -> Path:
    """Create a host-protected config for ``repo`` and point the module at it."""
    from hypergumbo_tracker import protected_config as pc

    root = tmp_path / "etc"
    d = root / pc.legible_repo_id(repo)
    d.mkdir(parents=True)
    (d / "config.yaml").write_text(yaml.dump(raw))
    monkeypatch.setattr(pc, "PROTECTED_ROOT", root)
    return d / "config.yaml"


class TestDetectSharedGroupProbesTrackerDirs:
    """``root`` is ``.agent/``, and a two-user setup chgrps one level deeper.

    The setup instructions chgrp ``.agent/tracker*`` and ``.git`` — not
    ``.agent/`` and not the checkout — so probing only ``root`` and
    ``root.parent`` would report "single-user" on a correctly configured box.
    """

    def test_shared_gid_on_tracker_dir_is_detected(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        primary = os.stat(root).st_gid
        shared = primary + 1
        tracker = root / "tracker"

        original_stat = Path.stat

        def mock_stat(self, *a, **kw):
            st = original_stat(self, *a, **kw)
            if self == tracker:
                m = MagicMock()
                m.st_gid = shared
                return m
            return st

        with (
            patch.object(Path, "stat", mock_stat),
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(pw_gid=primary),
            ),
        ):
            assert _detect_shared_group(root) == shared

    def test_still_none_when_everything_is_primary_group(
        self, tmp_path: Path
    ) -> None:
        root = _make_full_agent_dir(tmp_path)
        with patch(
            "hypergumbo_tracker.setup.pwd.getpwuid",
            return_value=MagicMock(pw_gid=os.stat(root).st_gid),
        ):
            assert _detect_shared_group(root) is None


class TestGroupSweepLeavesConfigModeAlone:
    """#10b sets 0444; #12 must not put group-write back on the next line.

    If the two checks disagree about the same file, the wizard never
    converges -- both report "fixed" on every run -- and config.yaml settles
    at 0464. In a shared group that contains the agent, 0464 means the agent
    can write whichever config it does not own, which is the exact boundary
    #10b exists to hold.
    """

    def _tree(self, tmp_path: Path) -> Path:
        root = _make_full_agent_dir(tmp_path)
        for d in (
            root / "tracker" / ".ops",
            root / "tracker-workspace",
            root / "tracker-workspace" / ".ops",
            root / "tracker-workspace" / "stealth",
        ):
            # Suppressed below: setgid + group-write IS the two-user
            # configuration under test; a stricter mode would not reproduce
            # the deployment this check has to work on.
            os.chmod(d, 0o2775)  # noqa: S103  # nosec B103
        return root

    @contextmanager
    def _as_two_user(self, root: Path):
        """Model a two-user box by declaring a DIFFERENT primary gid.

        The directories keep their real group and the files keep their real
        modes, so the permission arithmetic under test is the kernel's. The
        only fiction is which group the caller calls its own -- which is
        exactly what separates a two-user box from a single-user one, and
        unlike a real secondary group it is available on every CI runner.
        """
        import pwd as _pwd

        user = _pwd.getpwuid(os.getuid()).pw_name
        real_gid = os.stat(root).st_gid
        with (
            patch(
                "hypergumbo_tracker.setup.pwd.getpwuid",
                return_value=MagicMock(pw_gid=real_gid + 1, pw_name=user),
            ),
            patch(
                "hypergumbo_tracker.setup.grp.getgrgid",
                return_value=MagicMock(gr_name="shared", gr_mem=[user]),
            ),
        ):
            yield

    def test_config_keeps_0444_while_ops_files_still_get_group_write(
        self, tmp_path: Path
    ) -> None:
        root = self._tree(tmp_path)
        ws = root / "tracker-workspace"
        config = ws / "config.yaml"
        config.write_text("statuses: []\n")
        config.chmod(0o444)
        ops_file = ws / "tui_preferences.json"
        ops_file.write_text("{}")
        ops_file.chmod(0o600)

        with self._as_two_user(root):
            _check_group_permissions(root, None)

        assert config.stat().st_mode & 0o777 == 0o444, "sweep re-opened config.yaml"
        assert ops_file.stat().st_mode & 0o060 == 0o060, "sweep stopped working"

    def test_permission_and_group_checks_converge(self, tmp_path: Path) -> None:
        """Idempotence is the wizard's documented contract: repeated runs keep 0444."""
        root = self._tree(tmp_path)
        config = root / "tracker-workspace" / "config.yaml"
        config.write_text("statuses: []\n")
        config.chmod(0o644)

        modes = []
        for _ in range(3):
            with patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "someone"),
            ):
                _check_config_permissions(root, None)
            with self._as_two_user(root):
                _check_group_permissions(root, None)
            modes.append(config.stat().st_mode & 0o777)

        assert modes == [0o444, 0o444, 0o444], modes


class TestActorResolutionIsTwoUserAware:
    """Running as the agent account is expected on a two-user box, not a fault."""

    def test_agent_with_shared_group_is_ok(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        with (
            patch("hypergumbo_tracker.setup.resolve_actor",
                  return_value=("agent", "bot_agent")),
            patch("hypergumbo_tracker.setup._detect_shared_group",
                  return_value=1003),
        ):
            result = _check_actor_resolution(root)
        assert result.status == "ok"
        assert "two-user" in result.message

    def test_agent_without_shared_group_still_warns(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        with (
            patch("hypergumbo_tracker.setup.resolve_actor",
                  return_value=("agent", "bot_agent")),
            patch("hypergumbo_tracker.setup._detect_shared_group",
                  return_value=None),
        ):
            result = _check_actor_resolution(root)
        assert result.status == "warn"


class TestAuthoritativeConfig:
    """Every config-reading check must agree on which file the loader opens."""

    def test_in_repo_when_host_has_not_opted_in(self, tmp_path: Path) -> None:
        repo = _git_repo_with_agent_dir(tmp_path)
        path, protected = authoritative_config(repo / ".agent", repo)
        assert protected is False
        assert path == repo / ".agent" / "tracker" / "config.yaml"

    def test_protected_when_host_has(self, tmp_path: Path, monkeypatch) -> None:
        from helpers import make_test_config_dict

        repo = _git_repo_with_agent_dir(tmp_path)
        expected = _opt_in(monkeypatch, tmp_path, repo, make_test_config_dict())
        path, protected = authoritative_config(repo / ".agent", repo)
        assert protected is True
        assert path == expected

    def test_protected_but_missing_returns_the_expected_location(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from hypergumbo_tracker import protected_config as pc

        repo = _git_repo_with_agent_dir(tmp_path)
        root = tmp_path / "etc"
        root.mkdir()
        monkeypatch.setattr(pc, "PROTECTED_ROOT", root)
        path, protected = authoritative_config(repo / ".agent", repo)
        assert protected is True
        assert path == root / pc.legible_repo_id(repo) / "config.yaml"

    def test_ambiguous_root_is_protected_and_unusable(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from hypergumbo_tracker import protected_config as pc

        repo = _git_repo_with_agent_dir(tmp_path)
        root = tmp_path / "etc"
        digest = pc.legible_repo_id(repo).split("_")[0]
        (root / f"{digest}_one").mkdir(parents=True)
        (root / f"{digest}_two").mkdir(parents=True)
        monkeypatch.setattr(pc, "PROTECTED_ROOT", root)
        _path, protected = authoritative_config(repo / ".agent", repo)
        assert protected is True

    def test_no_repo_root_falls_back_to_in_repo(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        path, protected = authoritative_config(root, None)
        assert protected is False
        assert path == root / "tracker" / "config.yaml"


class TestChecksFollowTheProtectedConfig:
    """Under protection the in-repo file is a decoy — checks must not use it."""

    def test_validation_validates_the_protected_file_not_the_in_repo_one(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from helpers import make_test_config_dict

        repo = _git_repo_with_agent_dir(tmp_path)
        _opt_in(monkeypatch, tmp_path, repo, make_test_config_dict())
        # In-repo file is garbage; it must not affect the verdict.
        (repo / ".agent" / "tracker" / "config.yaml").write_text("kinds: 12345\n")
        result = _check_config_validation(repo / ".agent", repo)
        assert result.status == "ok"

    def test_validation_reports_a_broken_protected_file(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from helpers import make_test_config_dict

        repo = _git_repo_with_agent_dir(tmp_path)
        protected = _opt_in(monkeypatch, tmp_path, repo, make_test_config_dict())
        protected.write_text("kinds: 12345\n")  # scalar where a mapping belongs
        # A perfectly good in-repo file must not rescue it.
        (repo / ".agent" / "tracker" / "config.yaml").write_text(
            yaml.dump(make_test_config_dict())
        )
        result = _check_config_validation(repo / ".agent", repo)
        assert result.status == "error"

    def test_config_yaml_check_reports_the_protected_path(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from helpers import make_test_config_dict

        repo = _git_repo_with_agent_dir(tmp_path)
        protected = _opt_in(monkeypatch, tmp_path, repo, make_test_config_dict())
        result = _check_config_yaml(repo / ".agent", repo)
        assert result.status == "ok"
        assert str(protected) in result.message

    def test_config_yaml_check_errors_when_protected_file_missing(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from hypergumbo_tracker import protected_config as pc

        repo = _git_repo_with_agent_dir(tmp_path)
        root = tmp_path / "etc"
        root.mkdir()
        monkeypatch.setattr(pc, "PROTECTED_ROOT", root)
        (repo / ".agent" / "tracker" / "config.yaml").write_text("statuses: []\n")
        result = _check_config_yaml(repo / ".agent", repo)
        assert result.status == "error"
        assert "REFUSE" in result.message

    def test_config_yaml_check_errors_on_unparseable_protected_file(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        repo = _git_repo_with_agent_dir(tmp_path)
        protected = _opt_in(monkeypatch, tmp_path, repo, {"statuses": []})
        protected.write_text("[not a mapping]\n")
        result = _check_config_yaml(repo / ".agent", repo)
        assert result.status == "error"

    def test_check_6_does_not_create_an_in_repo_config_under_protection(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from helpers import make_test_config_dict

        repo = _git_repo_with_agent_dir(tmp_path)
        _opt_in(monkeypatch, tmp_path, repo, make_test_config_dict())
        _write_config_template(repo / ".agent")
        _check_config_yaml(repo / ".agent", repo)
        assert not (repo / ".agent" / "tracker" / "config.yaml").exists()

    def test_ownership_and_permission_checks_go_quiet_under_protection(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from helpers import make_test_config_dict

        repo = _git_repo_with_agent_dir(tmp_path)
        _opt_in(monkeypatch, tmp_path, repo, make_test_config_dict())
        decoy = repo / ".agent" / "tracker" / "config.yaml"
        decoy.write_text("statuses: []\n")
        decoy.chmod(0o666)
        for check in (_check_config_ownership, _check_config_permissions):
            result = check(repo / ".agent", repo)
            assert result.status == "ok", check.__name__
            assert "host-protected" in result.message

    def test_drift_compares_the_protected_config_to_the_tracked_template(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from helpers import make_test_config_dict

        repo = _git_repo_with_agent_dir(tmp_path)
        raw = make_test_config_dict()
        _opt_in(monkeypatch, tmp_path, repo, raw)
        template = dict(raw)
        template["kinds"] = dict(raw["kinds"])
        template["kinds"]["extra_kind"] = {"prefix": "EX", "description": "x"}
        (repo / ".agent" / "tracker" / "config.yaml.template").write_text(
            yaml.dump(template)
        )
        result = _check_config_drift(repo / ".agent", repo)
        assert result.status == "warn"
        assert "extra_kind" in "\n".join(result.details)


class TestProtectedConfigLeftoverWarning:
    """After opt-in the in-repo files are inert and actively misleading."""

    def test_warns_about_leftover_in_repo_configs(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        from helpers import make_test_config_dict

        import os as _os

        repo = _git_repo_with_agent_dir(tmp_path)
        protected = _opt_in(monkeypatch, tmp_path, repo, make_test_config_dict())
        (tmp_path / "etc").chmod(0o755)
        protected.parent.chmod(0o755)
        protected.chmod(0o644)
        (repo / ".agent" / "tracker" / "config.yaml").write_text("statuses: []\n")
        # A test cannot chown to root; drive the uid comparison instead, as
        # the sibling "in force" test does.
        monkeypatch.setattr(_os, "getuid", lambda: 999999)
        result = _check_protected_config(repo / ".agent", repo)
        assert result.status == "warn"
        body = "\n".join(result.details)
        assert "IGNORED by the loader" in body
        assert "rm " in body


# ---------------------------------------------------------------------------
# Check #23: install provenance (INV-hivog)
# ---------------------------------------------------------------------------


class TestWritersOtherThan:
    """Ownership, not just mode -- a mode-only audit misses the real case."""

    def test_clean_when_only_this_user_can_write(self, tmp_path: Path) -> None:
        d = tmp_path / "pkg"
        d.mkdir()
        d.chmod(0o755)
        assert _writers_other_than(d, os.getuid()) == []

    def test_flags_group_or_other_writable_component(self, tmp_path: Path) -> None:
        d = tmp_path / "pkg"
        d.mkdir()
        d.chmod(0o777)
        problems = _writers_other_than(d, os.getuid())
        assert any("group/other-writable" in p for p in problems)

    def test_flags_a_component_owned_by_someone_else(self, tmp_path: Path) -> None:
        """The deployment case: 0755 all the way down, but another user owns it.

        Root-owned components are exempt BY DESIGN, so on a root test runner
        (which is what CI is) the condition cannot be reached just by picking a
        different target uid -- everything is already uid 0 and therefore
        exempt. As root we can create a genuine non-root owner; as an ordinary
        user we own the fixture and vary the target instead. Either way the
        branch under test is the ownership limb, not the mode limb.
        """
        d = tmp_path / "pkg"
        d.mkdir()
        d.chmod(0o755)
        owner = d.stat().st_uid
        if owner == 0:
            os.chown(d, 12345, -1)
            target = os.getuid()
        else:
            target = owner + 12345
        problems = _writers_other_than(d, target)
        assert any("is owned by" in p for p in problems)

    def test_root_owned_components_are_trusted(self, tmp_path: Path) -> None:
        """/ and /home are root-owned; flagging them forever helps nobody."""
        problems = _writers_other_than(Path("/"), os.getuid() + 12345)
        assert problems == []


class TestCheckInstallProvenance:
    def test_agent_running_its_own_install_is_fine(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        with patch(
            "hypergumbo_tracker.setup.resolve_actor",
            return_value=("agent", "bot_agent"),
        ):
            result = _check_install_provenance(root, None)
        assert result.status == "ok"
        assert "agent" in result.message

    def test_human_on_a_private_install_is_fine(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        with (
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "alice"),
            ),
            patch("hypergumbo_tracker.setup._writers_other_than", return_value=[]),
        ):
            result = _check_install_provenance(root, None)
        assert result.status == "ok"
        assert "alice" in result.message

    def test_human_on_an_agent_writable_install_warns(self, tmp_path: Path) -> None:
        root = _make_full_agent_dir(tmp_path)
        with (
            patch(
                "hypergumbo_tracker.setup.resolve_actor",
                return_value=("human", "alice"),
            ),
            patch(
                "hypergumbo_tracker.setup._writers_other_than",
                return_value=[f"/somewhere is owned by bot_agent{i}" for i in range(9)],
            ),
        ):
            result = _check_install_provenance(root, None)
        assert result.status == "warn"
        body = "\n".join(result.details)
        # Honest about its own limits: it lives in the code it audits.
        assert "cannot detect a hostile agent" in body
        # Long lists are truncated rather than flooding the report.
        assert sum("is owned by bot_agent" in line for line in result.details) == 6

    def test_reports_editable_shape_when_inside_the_checkout(
        self, tmp_path: Path
    ) -> None:
        import hypergumbo_tracker

        pkg_parent = Path(hypergumbo_tracker.__file__).resolve().parents[3]
        root = _make_full_agent_dir(tmp_path)
        with patch(
            "hypergumbo_tracker.setup.resolve_actor",
            return_value=("agent", "bot_agent"),
        ):
            result = _check_install_provenance(root, pkg_parent)
        assert "editable, from the checkout" in result.message


class TestHumanInstallBlock:
    def test_sanitize_strips_embedded_credentials(self) -> None:
        dirty = "https://user:tok3n@codeberg.org/org/repo.git"
        assert "tok3n" not in _sanitize_remote(dirty)
        assert _sanitize_remote(dirty) == "https://codeberg.org/org/repo.git"

    @staticmethod
    def _repo(path: Path, **remotes: str) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", str(path)], check=True)  # noqa: S607
        for name, url in remotes.items():
            subprocess.run(["git", "-C", str(path), "remote", "add", name, url], check=True)  # noqa: S607
        return path

    @pytest.mark.parametrize("url", [
        "git@github.com:org/repo.git", "https://github.com/org/repo.git",
        "ssh://git@github.com/org/repo", "https://user:tok3n@github.com/org/repo.git",
    ])
    def test_a_public_origin_becomes_https(self, tmp_path: Path, url: str) -> None:
        assert _git_https_url(self._repo(tmp_path, origin=url)) == "https://github.com/org/repo"

    def test_a_self_hosted_origin_gives_way_to_a_public_remote(self, tmp_path: Path) -> None:
        repo = self._repo(tmp_path, origin="git@box:srv/repo.git",
                          public="https://gitlab.com/org/repo.git")
        assert _git_https_url(repo) == "https://gitlab.com/org/repo"

    def test_no_public_remote_yields_none(self, tmp_path: Path) -> None:
        assert _git_https_url(self._repo(tmp_path, origin="/srv/git/repo.git")) is None
        assert _git_https_url(tmp_path / "no-repository") is None

    def test_head_sha_read_and_failure(self, tmp_path: Path) -> None:
        repo = self._repo(tmp_path)
        assert _head_sha(repo) is None
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=a", "-c", "user.email=a@b",  # noqa: S607
                        "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        assert re.fullmatch(r"[0-9a-f]{40}", _head_sha(repo) or "")

    @staticmethod
    def _tracker_in(project: Path) -> Path:
        package = project / "src" / "hypergumbo_tracker"
        package.mkdir(parents=True)
        (project / "pyproject.toml").write_text("")
        return package

    def test_a_checkout_of_the_tracker_gives_its_own_address(self, tmp_path: Path) -> None:
        """The SHA is a suggestion to verify, never an instruction to trust."""
        repo = self._repo(tmp_path, origin="https://github.com/org/repo")
        package = self._tracker_in(repo / "packages" / "p")
        with patch("hypergumbo_tracker.setup._head_sha", return_value="deadbeef"):
            lines = "\n".join(_human_install_lines(repo, package))
        source = '"git+https://github.com/org/repo@<REVIEWED-SHA>#subdirectory=packages/p"'
        assert f"\npipx install --force {source}\n" in lines
        assert f"\n{_HUMAN_VENV}/bin/pip install {source}\n" in lines
        assert "deadbeef" in lines
        assert "on trust" in lines

    def test_any_other_repository_gets_the_released_package(self, tmp_path: Path) -> None:
        """Its own address would install that repository as the tracker."""
        repo = self._repo(tmp_path / "repo", origin="https://github.com/org/repo")
        elsewhere = self._tracker_in(tmp_path / "elsewhere")
        in_its_venv = repo / ".venv" / "lib" / "site-packages" / "hypergumbo_tracker"
        for where, package in ((repo, elsewhere), (repo, in_its_venv), (None, elsewhere)):
            lines = "\n".join(_human_install_lines(where, package))
            assert '\npipx install --force "hypergumbo-tracker"\n' in lines
            assert f'\n{_HUMAN_VENV}/bin/pip install "hypergumbo-tracker"\n' in lines
            assert "git+" not in lines

    @pytest.mark.parametrize("route", ["pipx", "venv"])
    def test_each_route_as_printed_leaves_htrac_on_the_same_path(
        self, tmp_path: Path, route: str
    ) -> None:
        """Run in a clean home with stand-ins for ``pipx`` and ``python3``
        that install what the real ones do: nothing is downloaded."""
        lines = [ln for ln in _human_install_lines(None, tmp_path) if ln[:1] not in ("", "#")]
        chosen = [ln for ln in lines if ln.startswith("pipx ") == (route == "pipx")]
        home, stand_ins = tmp_path / "home", tmp_path / "bin"
        home.mkdir()
        stand_ins.mkdir()
        put = 'printf "#!/bin/sh\\necho it runs\\n" > "$1" && chmod +x "$1"'
        (stand_ins / "pipx").write_text(
            '#!/bin/sh\nmkdir -p ~/.local/bin\nset -- ~/.local/bin/htrac\n' + put)
        (stand_ins / "python3").write_text(
            '#!/bin/sh\nd=$3\nmkdir -p "$d/bin"\nset -- "$d/bin/htrac"\n' + put
            + '\nset -- "$d/bin/pip"\n' + put)
        for made in stand_ins.iterdir():
            made.chmod(0o755)
        env = {"HOME": str(home), "PATH": f"{stand_ins}:/usr/bin:/bin"}
        for _again in range(2):
            subprocess.run(["sh", "-ec", "\n".join(chosen)], check=True, env=env,  # noqa: S607
                           capture_output=True)
            ran = subprocess.run(["sh", "-c", f"{_HUMAN_HTRAC} --version"], check=True,  # noqa: S607
                                 env=env, capture_output=True, text=True)
            assert ran.stdout == "it runs\n"


class TestStickyDirectoriesAreNotWritableByOthers:
    """A world-writable STICKY dir does not let others replace your file."""

    def test_sticky_world_writable_dir_is_not_flagged(self, tmp_path: Path) -> None:
        d = tmp_path / "sticky"
        d.mkdir()
        d.chmod(0o1777)
        flagged = [p for p in _writers_other_than(d, os.getuid()) if str(d) in p]
        assert flagged == []

    def test_non_sticky_world_writable_dir_is_flagged(self, tmp_path: Path) -> None:
        d = tmp_path / "open"
        d.mkdir()
        d.chmod(0o777)
        flagged = [p for p in _writers_other_than(d, os.getuid()) if str(d) in p]
        assert flagged and "group/other-writable" in flagged[0]
