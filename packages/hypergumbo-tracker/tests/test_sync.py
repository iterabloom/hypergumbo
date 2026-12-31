# SPDX-License-Identifier: MPL-2.0
"""Tests for hypergumbo_tracker.sync — streamlined tracker PR workflow.

Covers all functions in sync.py: pure helpers, API helpers, preflight checks,
the full do_sync workflow, the CLI handler, and the setup wizard check.

Mocking strategy:
- ``hypergumbo_tracker.sync._git`` for all git subprocess calls.
- ``urllib.request.urlopen`` for all HTTP API calls.
- ``time.sleep`` to avoid delays.
- Gate files use real ``tmp_path`` directories (no mocking needed).
- ``.env`` loading uses real temp files.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from http.client import HTTPResponse
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, call, patch

import pytest

from helpers import make_test_config

from hypergumbo_tracker.journal import (
    RecoverSuppressionLock,
    _flock_is_held,
)
from hypergumbo_tracker.sync import (
    PreflightResult,
    SyncResult,
    SyncGate,
    _api_call,
    _create_pr,
    _delete_remote_branch,
    _detect_api_base,
    _find_open_pr,
    _format_gate_holder_message,
    _git,
    _load_env,
    _check_pr_merged,
    _close_pr,
    _elem_state,
    _log,
    _merge_pr,
    _poll_ci,
    _short_item_ids,
    _format_sync_title,
    _snapshot_ops_files,
    _sum_added_lines,
    _union_restore_ops,
    check_sync_gate_held,
    do_sync,
    pending_sync_lines,
    preflight_check,
)


from hypergumbo_tracker.sync_log import (
    RETENTION_DAYS,
    _LOG_FILENAME_RE,
    _parse_log_date,
    gc_old_logs,
    init_sync_log,
    write_log,
)


@pytest.fixture(autouse=True)
def _hypergumbo_sync_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sync to ``origin``/``dev``, as a config without a ``sync`` section does.

    These tests build repositories with no tracker config, which load the
    built-in defaults (``origin``/``main``); what they pin is hypergumbo's
    sync, whose config has no ``sync`` section. ``test_sync_target`` tests
    the section itself.
    """
    from hypergumbo_tracker import sync

    monkeypatch.setattr(sync, "sync_target", lambda _repo_root: ("origin", "dev"))


@pytest.fixture
def held_sync_gate(tmp_path: Path):
    """Create a TRACKER_SYNC_PENDING file with an exclusive flock held."""
    git_dir = tmp_path / ".git"
    git_dir.mkdir(exist_ok=True)
    gate_path = git_dir / "TRACKER_SYNC_PENDING"
    fh = open(gate_path, "a+")
    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    fh.write(f"pid={os.getpid()}\nstarted={int(time.time())}\n")
    fh.flush()
    yield gate_path
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    fh.close()
    if gate_path.exists():
        gate_path.unlink()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_completed_process(
    stdout: str = "",
    stderr: str = "",
    returncode: int = 0,
) -> subprocess.CompletedProcess[str]:
    """Build a CompletedProcess for mocking _git."""
    return subprocess.CompletedProcess(
        args=["git"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def _make_preflight(
    tmp_path: Path,
    changed_files: list[str] | None = None,
    **overrides: Any,
) -> PreflightResult:
    """Build a valid PreflightResult for do_sync tests."""
    git_dir = tmp_path / ".git"
    git_dir.mkdir(exist_ok=True)
    defaults = {
        "ok": True,
        "repo_root": tmp_path,
        "git_dir": git_dir,
        "original_branch": "dev",
        "changed_files": changed_files or [".agent/tracker/.ops/.WI-test.ops"],
        "api_base": "https://codeberg.org/api/v1/repos/owner/repo",
        "forgejo_user": "testuser",
        "forgejo_token": "testtoken",
    }
    defaults.update(overrides)
    return PreflightResult(**defaults)


def _make_urlopen_response(
    body: dict[str, Any] | list[Any],
    status: int = 200,
) -> MagicMock:
    """Build a mock urlopen context manager response."""
    data = json.dumps(body).encode()
    resp = MagicMock()
    resp.status = status
    resp.read.return_value = data
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    return resp


# ---------------------------------------------------------------------------
# TestSyncGate (WI-nutin)
# ---------------------------------------------------------------------------


class TestSyncGate:
    """Tests for the fcntl-based sync gate (WI-nutin)."""

    def test_acquire_release_roundtrip(self, tmp_path: Path) -> None:
        gate = SyncGate(tmp_path / "TRACKER_SYNC_PENDING")
        acquired, msg = gate.try_acquire()
        assert acquired
        assert msg == ""
        assert gate.lock_path.exists()
        body = gate.lock_path.read_text()
        assert f"pid={os.getpid()}" in body
        assert "started=" in body
        gate.release()
        assert not gate.lock_path.exists()

    def test_release_is_idempotent(self, tmp_path: Path) -> None:
        gate = SyncGate(tmp_path / "TRACKER_SYNC_PENDING")
        gate.release()  # never acquired — must not raise
        acquired, _ = gate.try_acquire()
        assert acquired
        gate.release()
        gate.release()  # second call — must not raise

    def test_try_acquire_blocked_by_holder(self, tmp_path: Path) -> None:
        gate1 = SyncGate(tmp_path / "TRACKER_SYNC_PENDING")
        acquired1, _ = gate1.try_acquire()
        assert acquired1
        try:
            gate2 = SyncGate(tmp_path / "TRACKER_SYNC_PENDING")
            acquired2, msg = gate2.try_acquire()
            assert not acquired2
            assert "tracker sync gate locked" in msg
            assert f"PID {os.getpid()}" in msg
            assert "alive" in msg
            assert "retried automatically" in msg
        finally:
            gate1.release()

    def test_try_acquire_recovers_stale_marker(self, tmp_path: Path) -> None:
        """A pre-existing file with no live holder is reused (OS-level flock)."""
        stale = tmp_path / "TRACKER_SYNC_PENDING"
        stale.write_text("pid=99999\nstarted=1000000000\n")
        gate = SyncGate(stale)
        acquired, _ = gate.try_acquire()
        assert acquired
        # Body has been overwritten with our state
        body = stale.read_text()
        assert f"pid={os.getpid()}" in body
        assert "pid=99999" not in body
        gate.release()

    def test_update_pr_records_pr_number(self, tmp_path: Path) -> None:
        gate = SyncGate(tmp_path / "TRACKER_SYNC_PENDING")
        gate.try_acquire()
        try:
            gate.update_pr(42)
            body = gate.lock_path.read_text()
            assert "pr=42" in body
            assert f"pid={os.getpid()}" in body
        finally:
            gate.release()


class TestCheckSyncGateHeld:
    """Tests for check_sync_gate_held — non-destructive gate inspection."""

    def test_no_file_means_not_held(self, tmp_path: Path) -> None:
        held, msg = check_sync_gate_held(tmp_path / "TRACKER_SYNC_PENDING")
        assert not held
        assert msg == ""

    def test_held_when_holder_present(self, tmp_path: Path) -> None:
        gate = SyncGate(tmp_path / "TRACKER_SYNC_PENDING")
        gate.try_acquire()
        try:
            held, msg = check_sync_gate_held(gate.lock_path)
            assert held
            assert "tracker sync gate locked" in msg
            # File preserved while holder present
            assert gate.lock_path.exists()
        finally:
            gate.release()

    def test_stale_file_auto_cleaned(self, tmp_path: Path) -> None:
        """A file with no flock holder is cleaned up; check returns not-held."""
        stale = tmp_path / "TRACKER_SYNC_PENDING"
        stale.write_text("pid=99999\nstarted=1000000000\n")
        held, msg = check_sync_gate_held(stale)
        assert not held
        assert msg == ""
        assert not stale.exists()


class TestFormatGateHolderMessage:
    """Tests for the diagnostic message formatter."""

    def test_alive_holder_with_age_seconds(self) -> None:
        started = int(time.time()) - 10
        content = f"pid={os.getpid()}\nstarted={started}\n"
        msg = _format_gate_holder_message(content)
        assert "tracker sync gate locked" in msg
        assert f"PID {os.getpid()}" in msg
        assert "alive" in msg
        assert "started" in msg
        assert "ago" in msg
        assert "retried automatically" in msg

    def test_dead_holder_message(self) -> None:
        # PID 99999 is unlikely to exist on test runners
        content = f"pid=99999\nstarted={int(time.time()) - 5}\n"
        msg = _format_gate_holder_message(content)
        assert "DEAD" in msg
        assert "auto-clear" in msg or "Stale lock" in msg

    def test_age_minutes(self) -> None:
        content = f"pid={os.getpid()}\nstarted={int(time.time()) - 600}\n"
        msg = _format_gate_holder_message(content)
        assert "10m" in msg

    def test_age_hours(self) -> None:
        # 1h05m = 3900s
        content = f"pid={os.getpid()}\nstarted={int(time.time()) - 3900}\n"
        msg = _format_gate_holder_message(content)
        assert "1h05m" in msg

    def test_pr_number_in_message(self) -> None:
        content = (
            f"pid={os.getpid()}\nstarted={int(time.time())}\npr=1234\n"
        )
        msg = _format_gate_holder_message(content)
        assert "PR #1234" in msg

    def test_empty_content_safe(self) -> None:
        msg = _format_gate_holder_message("")
        assert "tracker sync gate locked" in msg

    def test_clamps_negative_age(self) -> None:
        # ``started`` in the future (clock skew) → age clamped to 0s.
        content = f"pid={os.getpid()}\nstarted={int(time.time()) + 999}\n"
        msg = _format_gate_holder_message(content)
        assert "0s ago" in msg

    def test_unparseable_pid_alive_state_omitted(self) -> None:
        # Non-numeric pid: no kill(0) check; alive_state stays empty.
        content = "pid=garbage\nstarted=invalid\n"
        msg = _format_gate_holder_message(content)
        # Doesn't crash; returns a generic message.
        assert "tracker sync gate locked" in msg


# ---------------------------------------------------------------------------
# TestGit (real subprocess)
# ---------------------------------------------------------------------------


class TestGit:
    """Tests for _git — real subprocess wrapper (unmocked)."""

    def test_git_version(self, tmp_path: Path) -> None:
        """Verify _git runs a real command and captures output."""
        result = _git(tmp_path, "version", check=False)
        assert result.returncode == 0
        assert "git version" in result.stdout

    def test_git_failure(self, tmp_path: Path) -> None:
        """Verify check=False returns non-zero without raising."""
        result = _git(tmp_path, "log", "--oneline", "-1", check=False)
        # tmp_path is not a git repo, so this fails
        assert result.returncode != 0

    def test_git_with_env(self, tmp_path: Path) -> None:
        """Verify env parameter merges with os.environ."""
        result = _git(
            tmp_path, "version", check=False,
            env={"MY_TEST_VAR": "hello"},
        )
        assert result.returncode == 0
        assert "git version" in result.stdout


# ---------------------------------------------------------------------------
# TestLoadEnv
# ---------------------------------------------------------------------------


class TestLoadEnv:
    """Tests for _load_env — .env file parsing."""

    def test_missing_file(self, tmp_path: Path) -> None:
        result = _load_env(tmp_path)
        assert result == {}

    def test_simple_kv(self, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text("FOO=bar\nBAZ=qux\n")
        result = _load_env(tmp_path)
        assert result == {"FOO": "bar", "BAZ": "qux"}

    def test_quoted_values(self, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text(
            'SINGLE=\'hello\'\nDOUBLE="world"\n'
        )
        result = _load_env(tmp_path)
        assert result == {"SINGLE": "hello", "DOUBLE": "world"}

    def test_comments_and_blanks(self, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text(
            "# this is a comment\n\nKEY=value\n# another comment\n"
        )
        result = _load_env(tmp_path)
        assert result == {"KEY": "value"}

    def test_value_with_equals(self, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text("URL=https://example.com?a=1&b=2\n")
        result = _load_env(tmp_path)
        assert result == {"URL": "https://example.com?a=1&b=2"}

    def test_no_equals_line_skipped(self, tmp_path: Path) -> None:
        (tmp_path / ".env").write_text("NOEQUALSSIGN\nGOOD=val\n")
        result = _load_env(tmp_path)
        assert result == {"GOOD": "val"}


# ---------------------------------------------------------------------------
# TestDetectApiBase
# ---------------------------------------------------------------------------


class TestDetectApiBase:
    """Tests for _detect_api_base — remote URL parsing."""

    @patch("hypergumbo_tracker.sync._git")
    def test_https_url(self, mock_git: MagicMock, tmp_path: Path) -> None:
        mock_git.return_value = _make_completed_process(
            stdout="https://codeberg.org/iterabloom/hypergumbo.git\n"
        )
        result = _detect_api_base(tmp_path)
        assert result == (
            "https://codeberg.org/api/v1/repos/iterabloom/hypergumbo"
        )

    @patch("hypergumbo_tracker.sync._git")
    def test_https_no_git_suffix(
        self, mock_git: MagicMock, tmp_path: Path
    ) -> None:
        mock_git.return_value = _make_completed_process(
            stdout="https://codeberg.org/owner/repo\n"
        )
        result = _detect_api_base(tmp_path)
        assert result == "https://codeberg.org/api/v1/repos/owner/repo"

    @patch("hypergumbo_tracker.sync._git")
    def test_ssh_url(self, mock_git: MagicMock, tmp_path: Path) -> None:
        mock_git.return_value = _make_completed_process(
            stdout="git@codeberg.org:owner/repo.git\n"
        )
        result = _detect_api_base(tmp_path)
        assert result == "https://codeberg.org/api/v1/repos/owner/repo"

    @patch("hypergumbo_tracker.sync._git")
    def test_custom_host(self, mock_git: MagicMock, tmp_path: Path) -> None:
        mock_git.return_value = _make_completed_process(
            stdout="https://git.example.com/myorg/myrepo.git\n"
        )
        result = _detect_api_base(tmp_path)
        assert result == (
            "https://git.example.com/api/v1/repos/myorg/myrepo"
        )

    @patch("hypergumbo_tracker.sync._git")
    def test_no_remote(self, mock_git: MagicMock, tmp_path: Path) -> None:
        mock_git.return_value = _make_completed_process(
            returncode=1, stderr="fatal: No such remote"
        )
        result = _detect_api_base(tmp_path)
        assert result == ""

    @patch("hypergumbo_tracker.sync._git")
    def test_https_embedded_credentials(
        self, mock_git: MagicMock, tmp_path: Path
    ) -> None:
        """URLs with embedded user:token@ are parsed correctly."""
        mock_git.return_value = _make_completed_process(
            stdout="https://agent:abc123token@codeberg.org/iterabloom/hypergumbo.git\n"
        )
        result = _detect_api_base(tmp_path)
        assert result == (
            "https://codeberg.org/api/v1/repos/iterabloom/hypergumbo"
        )

    @patch("hypergumbo_tracker.sync._git")
    def test_unparseable_url(
        self, mock_git: MagicMock, tmp_path: Path
    ) -> None:
        mock_git.return_value = _make_completed_process(
            stdout="file:///local/repo\n"
        )
        result = _detect_api_base(tmp_path)
        assert result == ""

    @patch("hypergumbo_tracker.sync._git")
    def test_github_https_url(
        self, mock_git: MagicMock, tmp_path: Path
    ) -> None:
        mock_git.return_value = _make_completed_process(
            stdout="https://github.com/iterabloom/hypergumbo.git\n"
        )
        result = _detect_api_base(tmp_path)
        assert result == "https://api.github.com/repos/iterabloom/hypergumbo"

    @patch("hypergumbo_tracker.sync._git")
    def test_github_ssh_url(
        self, mock_git: MagicMock, tmp_path: Path
    ) -> None:
        mock_git.return_value = _make_completed_process(
            stdout="git@github.com:iterabloom/hypergumbo.git\n"
        )
        result = _detect_api_base(tmp_path)
        assert result == "https://api.github.com/repos/iterabloom/hypergumbo"


# ---------------------------------------------------------------------------
# TestApiCall
# ---------------------------------------------------------------------------


class TestApiCall:
    """Tests for _api_call — urllib wrapper."""

    @patch("hypergumbo_tracker.sync.urlopen")
    def test_get_success(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _make_urlopen_response(
            {"state": "success"}, 200
        )
        status, body = _api_call(
            "GET", "https://api.example.com/test", "token123"
        )
        assert status == 200
        assert body == {"state": "success"}

    @patch("hypergumbo_tracker.sync.urlopen")
    def test_post_with_data(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.return_value = _make_urlopen_response({"ok": True}, 200)
        status, body = _api_call(
            "POST",
            "https://api.example.com/test",
            "token123",
            data={"key": "value"},
        )
        assert status == 200
        assert body == {"ok": True}

        # Verify the request had data
        req = mock_urlopen.call_args[0][0]
        assert req.data is not None
        assert json.loads(req.data) == {"key": "value"}

    @patch("hypergumbo_tracker.sync.urlopen")
    def test_http_error(self, mock_urlopen: MagicMock) -> None:
        from urllib.error import HTTPError

        error = HTTPError(
            "https://api.example.com/test",
            422,
            "Unprocessable",
            {},
            BytesIO(json.dumps({"message": "bad"}).encode()),
        )
        mock_urlopen.side_effect = error
        status, body = _api_call(
            "GET", "https://api.example.com/test", "token123"
        )
        assert status == 422
        assert body == {"message": "bad"}

    @patch("hypergumbo_tracker.sync.urlopen")
    def test_http_error_no_body(self, mock_urlopen: MagicMock) -> None:
        from urllib.error import HTTPError

        error = HTTPError(
            "https://api.example.com/test",
            500,
            "Server Error",
            {},
            BytesIO(b""),
        )
        mock_urlopen.side_effect = error
        status, body = _api_call(
            "GET", "https://api.example.com/test", "token123"
        )
        assert status == 500
        assert body is None

    @patch("hypergumbo_tracker.sync.urlopen")
    def test_network_error(self, mock_urlopen: MagicMock) -> None:
        from urllib.error import URLError

        mock_urlopen.side_effect = URLError("Connection refused")
        status, body = _api_call(
            "GET", "https://api.example.com/test", "token123"
        )
        assert status == 0
        assert body is None

    @patch("hypergumbo_tracker.sync.urlopen")
    def test_timeout_error(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = TimeoutError()
        status, body = _api_call(
            "GET", "https://api.example.com/test", "token123"
        )
        assert status == 0
        assert body is None

    @patch("hypergumbo_tracker.sync.urlopen")
    def test_os_error(self, mock_urlopen: MagicMock) -> None:
        mock_urlopen.side_effect = OSError("Network unreachable")
        status, body = _api_call(
            "GET", "https://api.example.com/test", "token123"
        )
        assert status == 0
        assert body is None

    @patch("hypergumbo_tracker.sync.urlopen")
    def test_http_error_unparseable_body(
        self, mock_urlopen: MagicMock
    ) -> None:
        from urllib.error import HTTPError

        error = HTTPError(
            "https://api.example.com/test",
            500,
            "Server Error",
            {},
            BytesIO(b"not json"),
        )
        mock_urlopen.side_effect = error
        status, body = _api_call(
            "GET", "https://api.example.com/test", "token123"
        )
        assert status == 500
        assert body is None

    @patch("hypergumbo_tracker.sync.urlopen")
    def test_empty_response_body(self, mock_urlopen: MagicMock) -> None:
        resp = MagicMock()
        resp.status = 204
        resp.read.return_value = b""
        resp.__enter__ = MagicMock(return_value=resp)
        resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = resp
        status, body = _api_call(
            "DELETE", "https://api.example.com/test", "token123"
        )
        assert status == 204
        assert body is None

    @patch("hypergumbo_tracker.sync.urlopen")
    def test_github_url_sets_github_headers(
        self, mock_urlopen: MagicMock
    ) -> None:
        """GitHub API calls carry the vnd.github Accept + pinned API version."""
        mock_urlopen.return_value = _make_urlopen_response({"ok": True}, 200)
        _api_call("GET", "https://api.github.com/repos/o/r/pulls/1", "tok")
        req = mock_urlopen.call_args[0][0]
        headers = {k.lower(): v for k, v in req.header_items()}
        assert headers["authorization"] == "token tok"
        assert headers["accept"] == "application/vnd.github+json"
        assert headers["x-github-api-version"] == "2022-11-28"


# ---------------------------------------------------------------------------
# TestFindOpenPr
# ---------------------------------------------------------------------------


class TestFindOpenPr:
    """Tests for _find_open_pr — PR discovery by branch name."""

    @patch("hypergumbo_tracker.sync._api_call")
    def test_found(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (
            200,
            [
                {
                    "number": 42,
                    "head": {"ref": "tracker-sync/20260218", "sha": "abc123"},
                },
            ],
        )
        result = _find_open_pr(
            "https://api.example.com/repos/o/r",
            "token",
            "tracker-sync/20260218",
        )
        assert result == (42, "abc123")

    @patch("hypergumbo_tracker.sync._api_call")
    def test_found_by_label(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (
            200,
            [
                {
                    "number": 99,
                    "head": {
                        "ref": "other",
                        "label": "tracker-sync/20260218",
                        "sha": "def456",
                    },
                },
            ],
        )
        result = _find_open_pr(
            "https://api.example.com/repos/o/r",
            "token",
            "tracker-sync/20260218",
        )
        assert result == (99, "def456")

    @patch("hypergumbo_tracker.sync._api_call")
    def test_not_found(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (
            200,
            [
                {
                    "number": 1,
                    "head": {"ref": "other-branch", "sha": "xyz"},
                },
            ],
        )
        result = _find_open_pr(
            "https://api.example.com/repos/o/r",
            "token",
            "tracker-sync/20260218",
        )
        assert result is None

    @patch("hypergumbo_tracker.sync._api_call")
    def test_api_failure(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (0, None)
        result = _find_open_pr(
            "https://api.example.com/repos/o/r",
            "token",
            "tracker-sync/20260218",
        )
        assert result is None

    @patch("hypergumbo_tracker.sync._api_call")
    def test_empty_list(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (200, [])
        result = _find_open_pr(
            "https://api.example.com/repos/o/r",
            "token",
            "tracker-sync/20260218",
        )
        assert result is None

    @patch("hypergumbo_tracker.sync._api_call")
    def test_non_list_body(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (200, {"error": "bad"})
        result = _find_open_pr(
            "https://api.example.com/repos/o/r",
            "token",
            "tracker-sync/20260218",
        )
        assert result is None

    @patch("hypergumbo_tracker.sync._api_call")
    def test_found_by_title_agit_flow(self, mock_api: MagicMock) -> None:
        """AGit flow PRs have refs/pull/N/head as ref — match by title."""
        mock_api.return_value = (
            200,
            [
                {
                    "number": 77,
                    "title": "tracker: sync 1 file(s)",
                    "head": {"ref": "refs/pull/77/head", "sha": "aaa111"},
                },
            ],
        )
        result = _find_open_pr(
            "https://api.example.com/repos/o/r",
            "token",
            "tracker-sync/20260218",
            title="tracker: sync 1 file(s)",
        )
        assert result == (77, "aaa111")

    @patch("hypergumbo_tracker.sync._api_call")
    def test_title_fallback_not_used_when_branch_matches(
        self, mock_api: MagicMock
    ) -> None:
        """Branch match takes priority over title match."""
        mock_api.return_value = (
            200,
            [
                {
                    "number": 10,
                    "title": "tracker: sync 1 file(s)",
                    "head": {
                        "ref": "tracker-sync/20260218",
                        "sha": "bbb222",
                    },
                },
            ],
        )
        result = _find_open_pr(
            "https://api.example.com/repos/o/r",
            "token",
            "tracker-sync/20260218",
            title="tracker: sync 1 file(s)",
        )
        assert result == (10, "bbb222")

    @patch("hypergumbo_tracker.sync._api_call")
    def test_title_fallback_no_match(self, mock_api: MagicMock) -> None:
        """No match when neither branch nor title match."""
        mock_api.return_value = (
            200,
            [
                {
                    "number": 5,
                    "title": "feat: something else",
                    "head": {"ref": "refs/pull/5/head", "sha": "ccc333"},
                },
            ],
        )
        result = _find_open_pr(
            "https://api.example.com/repos/o/r",
            "token",
            "tracker-sync/20260218",
            title="tracker: sync 1 file(s)",
        )
        assert result is None

    @patch("hypergumbo_tracker.sync._api_call")
    def test_no_title_fallback_without_title_arg(
        self, mock_api: MagicMock
    ) -> None:
        """Without title arg, AGit flow PR is not found."""
        mock_api.return_value = (
            200,
            [
                {
                    "number": 77,
                    "title": "tracker: sync 1 file(s)",
                    "head": {"ref": "refs/pull/77/head", "sha": "aaa111"},
                },
            ],
        )
        result = _find_open_pr(
            "https://api.example.com/repos/o/r",
            "token",
            "tracker-sync/20260218",
        )
        assert result is None


# ---------------------------------------------------------------------------
# TestCreatePr (GitHub write path)
# ---------------------------------------------------------------------------


class TestCreatePr:
    """Tests for _create_pr — explicit PR creation on the GitHub backend."""

    BASE = "https://api.github.com/repos/o/r"

    @patch("hypergumbo_tracker.sync._api_call")
    def test_created_201_returns_number_and_sha(
        self, mock_api: MagicMock
    ) -> None:
        """POST /pulls returns 201 with number + head SHA."""
        mock_api.return_value = (
            201,
            {"number": 77, "head": {"sha": "deadbeef"}},
        )
        result = _create_pr(
            self.BASE, "tok",
            head="tracker-sync/x", base="dev",
            title="tracker: sync", body="Automated tracker data sync",
        )
        assert result == (77, "deadbeef")
        # It POSTs to /pulls with head/base/title/body.
        assert mock_api.call_args[0][0] == "POST"
        assert mock_api.call_args[0][1] == f"{self.BASE}/pulls"
        assert mock_api.call_args.kwargs["data"] == {
            "title": "tracker: sync",
            "head": "tracker-sync/x",
            "base": "dev",
            "body": "Automated tracker data sync",
        }

    @patch("hypergumbo_tracker.sync._api_call")
    def test_missing_head_sha_defaults_empty(
        self, mock_api: MagicMock
    ) -> None:
        """A 201 without a head SHA yields an empty-string SHA."""
        mock_api.return_value = (201, {"number": 5})
        assert _create_pr(
            self.BASE, "tok", head="b", base="dev", title="t",
        ) == (5, "")

    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_already_exists_422_falls_back_to_find(
        self, mock_api: MagicMock, mock_find: MagicMock
    ) -> None:
        """422 (PR already exists) is idempotent → fall back to _find_open_pr."""
        mock_api.return_value = (422, {"message": "already exists"})
        mock_find.return_value = (99, "sha99")
        result = _create_pr(
            self.BASE, "tok", head="b", base="dev", title="t",
        )
        assert result == (99, "sha99")
        mock_find.assert_called_once_with(self.BASE, "tok", "b", title="t")

    @patch("hypergumbo_tracker.sync._api_call")
    def test_other_status_returns_none(self, mock_api: MagicMock) -> None:
        """Any non-201/422 status is a failure → None."""
        mock_api.return_value = (500, {"message": "boom"})
        assert _create_pr(
            self.BASE, "tok", head="b", base="dev", title="t",
        ) is None


# ---------------------------------------------------------------------------
# TestDeleteRemoteBranch (GitHub write path)
# ---------------------------------------------------------------------------


class TestDeleteRemoteBranch:
    """Tests for _delete_remote_branch — GitHub git-refs branch deletion."""

    BASE = "https://api.github.com/repos/o/r"

    @patch("hypergumbo_tracker.sync._api_call")
    def test_deleted_204_returns_true(self, mock_api: MagicMock) -> None:
        """204 (deleted) → True; DELETEs the git ref."""
        mock_api.return_value = (204, None)
        assert _delete_remote_branch(self.BASE, "tok", "tracker-sync/x")
        assert mock_api.call_args[0][0] == "DELETE"
        assert (
            mock_api.call_args[0][1]
            == f"{self.BASE}/git/refs/heads/tracker-sync/x"
        )

    @patch("hypergumbo_tracker.sync._api_call")
    def test_already_gone_422_returns_false(
        self, mock_api: MagicMock
    ) -> None:
        """A missing branch (422) is non-fatal → False (caller ignores)."""
        mock_api.return_value = (422, {"message": "Reference does not exist"})
        assert not _delete_remote_branch(self.BASE, "tok", "gone")


# ---------------------------------------------------------------------------
# TestPollCi
# ---------------------------------------------------------------------------


class TestPollCi:
    """Tests for _poll_ci — CI status polling."""

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_immediate_success(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        mock_time.monotonic.side_effect = [0, 1, 2]
        mock_time.sleep = MagicMock()
        mock_api.return_value = (
            200,
            {"state": "success", "statuses": [
                {"status": "success", "context": "CI / pytest"},
            ]},
        )
        result = _poll_ci(
            "https://api.example.com/repos/o/r", "token", "sha123"
        )
        assert result == "success"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_pending_then_success(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        # deadline(0)+start(10)+while(20)+stale_check(30)+while(40)
        mock_time.monotonic.side_effect = [0, 10, 20, 30, 40]
        mock_time.sleep = MagicMock()
        mock_api.side_effect = [
            (200, {"state": "pending", "statuses": [
                {"status": "pending", "context": "CI / pytest"},
            ]}),
            (200, {"state": "success", "statuses": [
                {"status": "success", "context": "CI / pytest"},
            ]}),
        ]
        result = _poll_ci(
            "https://api.example.com/repos/o/r",
            "token",
            "sha123",
            poll_interval=5,
            timeout=300,
        )
        assert result == "success"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_failure(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        mock_time.monotonic.side_effect = [0, 0, 1]
        mock_time.sleep = MagicMock()
        mock_api.return_value = (
            200,
            {"state": "failure", "statuses": [
                {"status": "failure", "context": "CI / pytest"},
            ]},
        )
        result = _poll_ci(
            "https://api.example.com/repos/o/r", "token", "sha123"
        )
        assert result == "failure"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_error_state(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        mock_time.monotonic.side_effect = [0, 0, 1]
        mock_time.sleep = MagicMock()
        mock_api.return_value = (
            200,
            {"state": "error", "statuses": [
                {"status": "error", "context": "CI / pytest"},
            ]},
        )
        result = _poll_ci(
            "https://api.example.com/repos/o/r", "token", "sha123"
        )
        assert result == "failure"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_timeout(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        # deadline(0)+start(5)+while(10)+stale_check(20)+while(301)
        mock_time.monotonic.side_effect = [0, 5, 10, 20, 301]
        mock_time.sleep = MagicMock()
        mock_api.return_value = (
            200,
            {"state": "pending", "statuses": [
                {"status": "pending", "context": "CI / pytest"},
            ]},
        )
        result = _poll_ci(
            "https://api.example.com/repos/o/r",
            "token",
            "sha123",
            timeout=300,
        )
        assert result == "timeout"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_empty_statuses_waits_for_ci(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        """Don't return success when no statuses exist — CI hasn't started."""
        mock_time.monotonic.side_effect = [0, 5, 10, 15, 20]
        mock_time.sleep = MagicMock()
        mock_api.side_effect = [
            (200, {"state": "success", "statuses": []}),  # no CI yet
            (200, {"state": "success", "statuses": []}),  # still nothing
            (200, {"state": "success", "statuses": [      # CI finished
                {"status": "success", "context": "CI / pytest"},
            ]}),
        ]
        result = _poll_ci(
            "https://api.example.com/repos/o/r",
            "token",
            "sha123",
            timeout=300,
        )
        assert result == "success"
        # Should have slept twice while waiting for statuses
        assert mock_time.sleep.call_count == 2

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_sole_holdout_bypass(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        # deadline(0)+start(61)+while(62)+holdout_check(63)
        mock_time.monotonic.side_effect = [0, 61, 62, 63]
        mock_time.sleep = MagicMock()
        mock_api.return_value = (
            200,
            {
                "state": "pending",
                "statuses": [
                    {"status": "success", "context": "tracker-ci"},
                    {"status": "pending", "context": "other-ci"},
                ],
            },
        )
        result = _poll_ci(
            "https://api.example.com/repos/o/r",
            "token",
            "sha123",
            timeout=300,
        )
        assert result == "success"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_api_error_retries(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        # API fails, then succeeds
        mock_time.monotonic.side_effect = [0, 5, 10, 15]
        mock_time.sleep = MagicMock()
        mock_api.side_effect = [
            (0, None),  # network error
            (200, {"state": "success", "statuses": [
                {"status": "success", "context": "CI / pytest"},
            ]}),  # success
        ]
        result = _poll_ci(
            "https://api.example.com/repos/o/r",
            "token",
            "sha123",
            timeout=300,
        )
        assert result == "success"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_non_dict_body_retries(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        # deadline(0)+start(5)+while(10)+while(301)
        mock_time.monotonic.side_effect = [0, 5, 10, 301]
        mock_time.sleep = MagicMock()
        mock_api.return_value = (200, [])  # non-dict body
        result = _poll_ci(
            "https://api.example.com/repos/o/r",
            "token",
            "sha123",
            timeout=300,
        )
        assert result == "timeout"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_stale_pending_detection(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        """Return stale_pending when all jobs stay pending past threshold."""
        # monotonic: start=0, first poll at 5, second at 95 (past 90s threshold)
        mock_time.monotonic.side_effect = [0, 0, 5, 5, 95, 95]
        mock_time.sleep = MagicMock()
        mock_api.return_value = (
            200,
            {"state": "pending", "statuses": [
                {"status": "pending", "context": "Tracker CI / tracker-ci"},
            ]},
        )
        result = _poll_ci(
            "https://api.example.com/repos/o/r",
            "token",
            "sha123",
            timeout=600,
            stale_pending_threshold=90,
        )
        assert result == "stale_pending"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_stale_pending_not_triggered_when_job_starts(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        """No stale_pending if a job transitions out of pending."""
        # First poll: pending. Second poll (past threshold): success.
        mock_time.monotonic.side_effect = [0, 0, 5, 5, 95, 95]
        mock_time.sleep = MagicMock()
        mock_api.side_effect = [
            (200, {"state": "pending", "statuses": [
                {"status": "pending", "context": "Tracker CI / tracker-ci"},
            ]}),
            (200, {"state": "success", "statuses": [
                {"status": "success", "context": "Tracker CI / tracker-ci"},
            ]}),
        ]
        result = _poll_ci(
            "https://api.example.com/repos/o/r",
            "token",
            "sha123",
            timeout=600,
            stale_pending_threshold=90,
        )
        assert result == "success"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_stale_pending_skipped_when_running(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        """No stale_pending if a job is running (not pending) before threshold."""
        mock_time.monotonic.side_effect = [0, 0, 50, 50, 95, 95, 120, 120]
        mock_time.sleep = MagicMock()
        mock_api.side_effect = [
            (200, {"state": "pending", "statuses": [
                {"status": "pending", "context": "a"},
                {"status": "success", "context": "b"},  # one already done
            ]}),
            (200, {"state": "pending", "statuses": [
                {"status": "pending", "context": "a"},
                {"status": "success", "context": "b"},
            ]}),
            (200, {"state": "success", "statuses": [
                {"status": "success", "context": "a"},
                {"status": "success", "context": "b"},
            ]}),
        ]
        result = _poll_ci(
            "https://api.example.com/repos/o/r",
            "token",
            "sha123",
            timeout=600,
            stale_pending_threshold=90,
        )
        assert result == "success"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_github_single_pending_not_stale_then_success(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        """Woodpecker's single pending status must not trip stale-pending.

        On GitHub, Woodpecker posts one ``ci/woodpecker/pr/woodpecker`` status
        that stays ``pending`` for the whole build.  With correct per-element
        reads, the forgejo stale-pending heuristic would fire on every real
        build (no element ever leaves pending) — so the github backend must
        treat a non-empty statuses list as "started" instead.  Same input on
        forgejo returns ``stale_pending`` (see test_stale_pending_detection).
        """
        # deadline(0) start(0) while(5) while(95 > 90 threshold) while(100)
        mock_time.monotonic.side_effect = [0, 0, 5, 95, 100]
        mock_time.sleep = MagicMock()
        mock_api.side_effect = [
            (200, {"state": "pending", "statuses": [
                {"state": "pending", "context": "ci/woodpecker/pr/woodpecker"},
            ]}),
            (200, {"state": "pending", "statuses": [
                {"state": "pending", "context": "ci/woodpecker/pr/woodpecker"},
            ]}),
            (200, {"state": "success", "statuses": [
                {"state": "success", "context": "ci/woodpecker/pr/woodpecker"},
            ]}),
        ]
        result = _poll_ci(
            "https://api.github.com/repos/o/r",
            "token",
            "sha123",
            timeout=600,
            stale_pending_threshold=90,
            backend="github",
        )
        assert result == "success"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._api_call")
    def test_github_sole_holdout_reads_state_field(
        self, mock_api: MagicMock, mock_time: MagicMock
    ) -> None:
        """Sole-holdout bypass must read the github ``state`` element field.

        GitHub combined-status elements key the per-element state as ``state``;
        if the bypass read ``status`` both elements would look
        non-success and the bypass would never fire.
        """
        # deadline(0) start(0) while(61) holdout_check(62 > 60)
        mock_time.monotonic.side_effect = [0, 0, 61, 62]
        mock_time.sleep = MagicMock()
        mock_api.return_value = (
            200,
            {
                "state": "pending",
                "statuses": [
                    {"state": "success", "context": "a"},
                    {"state": "pending", "context": "b"},
                ],
            },
        )
        result = _poll_ci(
            "https://api.github.com/repos/o/r",
            "token",
            "sha123",
            timeout=300,
            backend="github",
        )
        assert result == "success"

    def test_elem_state_prefers_github_field(self) -> None:
        """_elem_state returns github ``state``, else falls back to ``status``."""
        assert _elem_state({"state": "success"}) == "success"
        assert _elem_state({"status": "pending"}) == "pending"
        assert _elem_state({"state": "failure", "status": "x"}) == "failure"
        assert _elem_state({}) is None


# ---------------------------------------------------------------------------
# TestClosePr
# ---------------------------------------------------------------------------


class TestClosePr:
    """Tests for _close_pr."""

    @patch("hypergumbo_tracker.sync._api_call")
    def test_close_success(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (200, {"state": "closed"})
        assert _close_pr("https://api.example.com/repos/o/r", "tok", 42)
        mock_api.assert_called_once_with(
            "PATCH",
            "https://api.example.com/repos/o/r/pulls/42",
            "tok",
            data={"state": "closed"},
        )

    @patch("hypergumbo_tracker.sync._api_call")
    def test_close_failure(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (404, None)
        assert not _close_pr("https://api.example.com/repos/o/r", "tok", 99)


# ---------------------------------------------------------------------------
# TestMergePr
# ---------------------------------------------------------------------------


class TestLog:
    """Tests for _log — stderr diagnostic helper."""

    def test_writes_to_stderr(self, capsys: Any) -> None:
        _log("hello world")
        assert capsys.readouterr().err == "sync: hello world\n"


class TestCheckPrMerged:
    """Tests for _check_pr_merged — verify PR merged state."""

    @patch("hypergumbo_tracker.sync._api_call")
    def test_merged(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (200, {"merged": True})
        assert _check_pr_merged("https://api.example.com/repos/o/r", "t", 1)

    @patch("hypergumbo_tracker.sync._api_call")
    def test_not_merged(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (200, {"merged": False})
        assert not _check_pr_merged(
            "https://api.example.com/repos/o/r", "t", 1
        )

    @patch("hypergumbo_tracker.sync._api_call")
    def test_api_failure(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (0, None)
        assert not _check_pr_merged(
            "https://api.example.com/repos/o/r", "t", 1
        )

    @patch("hypergumbo_tracker.sync._api_call")
    def test_non_dict_body(self, mock_api: MagicMock) -> None:
        mock_api.return_value = (200, [])
        assert not _check_pr_merged(
            "https://api.example.com/repos/o/r", "t", 1
        )


class TestMergePr:
    """Tests for _merge_pr — cascading merge strategies."""

    BASE = "https://api.example.com/repos/o/r"

    @patch("hypergumbo_tracker.sync._api_call")
    def test_fast_forward_204(self, mock_api: MagicMock) -> None:
        """Fast-forward returns 204 — immediate success."""
        mock_api.return_value = (204, None)
        assert _merge_pr(self.BASE, "token", 42)
        # Only one call (fast-forward), no fallback needed
        assert mock_api.call_count == 1

    @patch("hypergumbo_tracker.sync._api_call")
    def test_fast_forward_200_verified(self, mock_api: MagicMock) -> None:
        """Fast-forward returns 200, verified merged via GET."""
        mock_api.side_effect = [
            (200, {"merged": False}),  # POST ff — ambiguous 200
            (200, {"merged": True}),   # GET check — actually merged
        ]
        assert _merge_pr(self.BASE, "token", 42)
        assert mock_api.call_count == 2

    @patch("hypergumbo_tracker.sync._api_call")
    def test_fast_forward_200_not_merged_rebase_succeeds(
        self, mock_api: MagicMock
    ) -> None:
        """Fast-forward 200 but not merged, rebase 204 succeeds."""
        mock_api.side_effect = [
            (200, {"merged": False}),  # POST ff
            (200, {"merged": False}),  # GET check — not merged
            (204, None),               # POST rebase — success
        ]
        assert _merge_pr(self.BASE, "token", 42)
        assert mock_api.call_count == 3

    @patch("hypergumbo_tracker.sync._api_call")
    def test_all_strategies_fail(self, mock_api: MagicMock) -> None:
        """All three strategies fail — returns False."""
        mock_api.side_effect = [
            (500, {"message": "error"}),  # POST ff
            (500, {"message": "error"}),  # POST rebase
            (500, {"message": "error"}),  # POST merge
        ]
        assert not _merge_pr(self.BASE, "token", 42)

    @patch("hypergumbo_tracker.sync._api_call")
    def test_ff_and_rebase_fail_merge_commit_succeeds(
        self, mock_api: MagicMock
    ) -> None:
        """Fast-forward and rebase both fail, merge commit works."""
        mock_api.side_effect = [
            (200, {"merged": False}),  # POST ff
            (200, {"merged": False}),  # GET check — not merged
            (200, {"merged": False}),  # POST rebase
            (200, {"merged": False}),  # GET check — not merged
            (200, {"merged": False}),  # POST merge
            (200, {"merged": True}),   # GET check — merged!
        ]
        assert _merge_pr(self.BASE, "token", 42)
        assert mock_api.call_count == 6

    @patch("hypergumbo_tracker.sync._api_call")
    def test_already_merged_405(self, mock_api: MagicMock) -> None:
        """405 on fast-forward, PR already merged."""
        mock_api.side_effect = [
            (405, {"message": "already merged"}),
            (200, {"merged": True}),  # GET check — already merged
        ]
        assert _merge_pr(self.BASE, "token", 42)

    @patch("hypergumbo_tracker.sync._api_call")
    def test_409_not_merged_falls_through(
        self, mock_api: MagicMock
    ) -> None:
        """409 on fast-forward, not merged, tries next strategy."""
        mock_api.side_effect = [
            (409, {"message": "conflict"}),   # POST ff
            (200, {"merged": False}),          # GET check
            (204, None),                       # POST rebase — success
        ]
        assert _merge_pr(self.BASE, "token", 42)
        assert mock_api.call_count == 3

    @patch("hypergumbo_tracker.sync._api_call")
    def test_405_api_check_fails_tries_next(
        self, mock_api: MagicMock
    ) -> None:
        """405 on ff, API check fails, tries rebase."""
        mock_api.side_effect = [
            (405, {"message": "blocked"}),
            (0, None),    # GET check fails
            (204, None),  # POST rebase — success
        ]
        assert _merge_pr(self.BASE, "token", 42)

    @patch("hypergumbo_tracker.sync._api_call")
    def test_all_blocked_all_not_merged(
        self, mock_api: MagicMock
    ) -> None:
        """All strategies get 405/409, never actually merged."""
        mock_api.side_effect = [
            (405, {"message": "blocked"}),
            (200, {"merged": False}),  # GET check
            (409, {"message": "conflict"}),
            (200, {"merged": False}),  # GET check
            (405, {"message": "blocked"}),
            (200, {"merged": False}),  # GET check
        ]
        assert not _merge_pr(self.BASE, "token", 42)

    # --- GitHub backend: PUT {merge_method}, 200+{merged:true} ---

    @patch("hypergumbo_tracker.sync._api_call")
    def test_github_rebase_200_merged_true(self, mock_api: MagicMock) -> None:
        """GitHub rebase returns 200 with merged:true → success (no GET)."""
        mock_api.return_value = (200, {"merged": True, "sha": "abc"})
        assert _merge_pr(self.BASE, "token", 42, backend="github")
        # One call only — the merged:true short-circuits without a verify GET.
        assert mock_api.call_count == 1
        # It uses PUT + merge_method=rebase (NOT POST/Do).
        assert mock_api.call_args[0][0] == "PUT"
        assert mock_api.call_args.kwargs["data"] == {"merge_method": "rebase"}

    @patch("hypergumbo_tracker.sync._api_call")
    def test_github_rebase_405_then_merge_commit_succeeds(
        self, mock_api: MagicMock
    ) -> None:
        """GitHub rebase 405 (not mergeable), merge-commit 200 merged:true."""
        mock_api.side_effect = [
            (405, {"message": "not mergeable"}),  # PUT rebase
            (200, {"merged": False}),              # GET check — not merged
            (200, {"merged": True}),               # PUT merge commit — merged
        ]
        assert _merge_pr(self.BASE, "token", 42, backend="github")
        assert mock_api.call_count == 3
        # Second merge attempt used merge_method=merge.
        put_calls = [c for c in mock_api.call_args_list if c[0][0] == "PUT"]
        assert put_calls[-1].kwargs["data"] == {"merge_method": "merge"}

    @patch("hypergumbo_tracker.sync._api_call")
    def test_github_200_without_merged_flag_verified_via_get(
        self, mock_api: MagicMock
    ) -> None:
        """GitHub 200 lacking merged:true falls back to the verify GET."""
        mock_api.side_effect = [
            (200, {"state": "open"}),  # PUT rebase — ambiguous 200
            (200, {"merged": True}),   # GET check — actually merged
        ]
        assert _merge_pr(self.BASE, "token", 42, backend="github")
        assert mock_api.call_count == 2

    @patch("hypergumbo_tracker.sync._api_call")
    def test_github_both_strategies_fail(self, mock_api: MagicMock) -> None:
        """GitHub rebase + merge-commit both fail → False (only 2 strategies)."""
        mock_api.side_effect = [
            (409, {"message": "conflict"}),  # PUT rebase
            (200, {"merged": False}),         # GET check
            (409, {"message": "conflict"}),  # PUT merge commit
            (200, {"merged": False}),         # GET check
        ]
        assert not _merge_pr(self.BASE, "token", 42, backend="github")
        # Only two merge strategies on GitHub (rebase, merge) — 4 calls total.
        assert mock_api.call_count == 4


# ---------------------------------------------------------------------------
# TestPreflightCheck
# ---------------------------------------------------------------------------


class TestPreflightCheck:
    """Tests for preflight_check — sequential pre-sync validation."""

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_not_a_git_repo(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_git.return_value = _make_completed_process(
            returncode=1, stderr="not a git repo"
        )
        result = preflight_check(tmp_path)
        assert not result.ok
        assert "not a git repository" in result.error

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_pr_pending_gate(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "PR_PENDING").write_text("123\n")
        mock_git.return_value = _make_completed_process(
            stdout=str(git_dir)
        )
        result = preflight_check(tmp_path)
        assert not result.ok
        assert result.error == (
            "a pull request is in flight: .git/PR_PENDING, the pull-request gate "
            "file (hypergumbo's auto-pr writes it while its pull request is in "
            "flight) exists. Wait until it is removed."
        )

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_sync_pending_gate(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
        held_sync_gate: Path,
    ) -> None:
        """Preflight rejects when the sync gate is held by an OS-level flock."""
        git_dir = held_sync_gate.parent
        mock_git.return_value = _make_completed_process(
            stdout=str(git_dir)
        )
        result = preflight_check(tmp_path)
        assert not result.ok
        assert "tracker sync gate locked" in result.error
        assert f"PID {os.getpid()}" in result.error

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_stale_sync_marker_auto_recovery(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        """A TRACKER_SYNC_PENDING file with no flock holder is auto-cleaned.

        A SIGKILLed prior holder leaves the marker on disk, but the OS has
        released the flock. ``check_sync_gate_held`` observes no holder,
        removes the stale file, and preflight proceeds (WI-nutin).
        """
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        gate = git_dir / "TRACKER_SYNC_PENDING"
        gate.write_text("pid=99999\nstarted=1000000000\n")
        mock_git.return_value = _make_completed_process(
            stdout=str(git_dir)
        )
        # First call: reaches the gate check, observes no holder, cleans up.
        # Subsequent preflight steps need real data we don't supply, but
        # the sync_pending check is what we're verifying — gate file removal.
        preflight_check(tmp_path)
        assert not gate.exists()

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_no_write_access_to_refs_heads(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Fail fast when user lacks write access to .git/refs/heads/."""
        git_dir = tmp_path / ".git"
        refs_heads = git_dir / "refs" / "heads"
        refs_heads.mkdir(parents=True)
        mock_git.return_value = _make_completed_process(
            stdout=str(git_dir)
        )
        with patch("hypergumbo_tracker.sync.os.access", return_value=False):
            result = preflight_check(tmp_path)
        assert not result.ok
        assert "no write access" in result.error

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_detached_head(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(returncode=1),  # branch --show-current
        ]
        result = preflight_check(tmp_path)
        assert not result.ok
        assert "detached HEAD" in result.error

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_staged_non_tracker_files(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout="src/main.py\n"),  # diff --cached
        ]
        result = preflight_check(tmp_path)
        assert not result.ok
        assert "non-tracker files" in result.error

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_nothing_to_sync(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached (empty)
            _make_completed_process(stdout=""),  # status --porcelain (empty)
        ]
        result = preflight_check(tmp_path)
        assert result.ok
        assert result.changed_files == []

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_no_token(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        monkeypatch.delenv("FORGEJO_TOKEN", raising=False)
        monkeypatch.delenv("HG_GITHUB_TOKEN", raising=False)
        mock_env.return_value = {}
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),  # status
        ]
        result = preflight_check(tmp_path)
        assert not result.ok
        assert "FORGEJO_TOKEN" in result.error

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_no_git_identity(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        mock_env.return_value = {"FORGEJO_TOKEN": "tok"}
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),  # status
            _make_completed_process(stdout=""),  # user.name (empty)
            _make_completed_process(stdout=""),  # user.email (empty)
        ]
        result = preflight_check(tmp_path)
        assert not result.ok
        assert "git identity" in result.error

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_no_remote(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        mock_env.return_value = {"FORGEJO_TOKEN": "tok"}
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),  # status
            _make_completed_process(stdout="Test User\n"),  # user.name
            _make_completed_process(stdout="test@test.com\n"),  # user.email
            _make_completed_process(returncode=1),  # remote get-url
        ]
        result = preflight_check(tmp_path)
        assert not result.ok
        assert "no remote" in result.error

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_no_api_base(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        mock_env.return_value = {"FORGEJO_TOKEN": "tok"}
        mock_api_base.return_value = ""
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),  # status
            _make_completed_process(stdout="Test User\n"),  # user.name
            _make_completed_process(stdout="test@test.com\n"),  # user.email
            _make_completed_process(
                stdout="https://codeberg.org/o/r.git\n"
            ),  # remote
            # No forge in the URL: the remote is asked whether it is one
            # that merges what is pushed to it. It shows no such ref.
            _make_completed_process(stdout=""),  # ls-remote
        ]
        result = preflight_check(tmp_path)
        assert not result.ok
        assert "API URL" in result.error
        assert mock_git.call_args.args[1] == "ls-remote"

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_happy_path(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        mock_env.return_value = {
            "FORGEJO_TOKEN": "tok",
            "FORGEJO_USER": "user",
        }
        mock_api_base.return_value = (
            "https://codeberg.org/api/v1/repos/o/r"
        )
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),  # status
            _make_completed_process(stdout="Test User\n"),  # user.name
            _make_completed_process(stdout="test@test.com\n"),  # user.email
            _make_completed_process(
                stdout="https://codeberg.org/o/r.git\n"
            ),  # remote
        ]
        result = preflight_check(tmp_path)
        assert result.ok
        assert result.original_branch == "dev"
        assert len(result.changed_files) == 1
        assert result.forgejo_token == "tok"
        assert result.forgejo_user == "user"
        assert result.backend == "forgejo"

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_backend_github_for_github_origin(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        """A github.com origin yields backend='github' on the preflight."""
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        mock_env.return_value = {
            "FORGEJO_TOKEN": "tok",
            "FORGEJO_USER": "u",
            "HG_GITHUB_TOKEN": "ghp_maintainer",
        }
        mock_api_base.return_value = (
            "https://api.github.com/repos/iterabloom/hypergumbo"
        )
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),  # status
            _make_completed_process(stdout="Test User\n"),  # user.name
            _make_completed_process(stdout="test@test.com\n"),  # user.email
            _make_completed_process(
                stdout="https://github.com/iterabloom/hypergumbo.git\n"
            ),  # remote
        ]
        result = preflight_check(tmp_path)
        assert result.ok
        assert result.backend == "github"
        # The github backend authenticates with the maintainer PAT, NOT the
        # Codeberg FORGEJO_TOKEN (which would 401 against github.com); username
        # is the conventional token-auth placeholder.
        assert result.forgejo_token == "ghp_maintainer"
        assert result.forgejo_user == "x-access-token"

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_github_backend_missing_github_token_errors(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A github origin with only FORGEJO_TOKEN (no HG_GITHUB_TOKEN) fails
        preflight — the Codeberg token would 401 against github.com, so we
        require the maintainer PAT and say so."""
        monkeypatch.delenv("HG_GITHUB_TOKEN", raising=False)
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        mock_env.return_value = {"FORGEJO_TOKEN": "cb-tok", "FORGEJO_USER": "u"}
        mock_api_base.return_value = (
            "https://api.github.com/repos/iterabloom/hypergumbo"
        )
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),  # status
            _make_completed_process(stdout="Test User\n"),  # user.name
            _make_completed_process(stdout="test@test.com\n"),  # user.email
            _make_completed_process(
                stdout="https://github.com/iterabloom/hypergumbo.git\n"
            ),  # remote
        ]
        result = preflight_check(tmp_path)
        assert not result.ok
        assert "HG_GITHUB_TOKEN" in result.error

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_github_backend_token_from_os_environ(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """HG_GITHUB_TOKEN is honored from os.environ when absent from .env."""
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        monkeypatch.setenv("HG_GITHUB_TOKEN", "ghp_from_env")
        mock_env.return_value = {"FORGEJO_TOKEN": "cb-tok"}  # no .env github tok
        mock_api_base.return_value = (
            "https://api.github.com/repos/iterabloom/hypergumbo"
        )
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),  # status
            _make_completed_process(stdout="Test User\n"),  # user.name
            _make_completed_process(stdout="test@test.com\n"),  # user.email
            _make_completed_process(
                stdout="https://github.com/iterabloom/hypergumbo.git\n"
            ),  # remote
        ]
        result = preflight_check(tmp_path)
        assert result.ok
        assert result.backend == "github"
        assert result.forgejo_token == "ghp_from_env"
        assert result.forgejo_user == "x-access-token"

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_relative_git_dir(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        """When git rev-parse --git-dir returns a relative path."""
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        mock_env.return_value = {"FORGEJO_TOKEN": "tok"}
        mock_api_base.return_value = "https://codeberg.org/api/v1/repos/o/r"
        mock_git.side_effect = [
            _make_completed_process(stdout=".git"),  # relative path
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),  # status
            _make_completed_process(stdout="User\n"),  # user.name
            _make_completed_process(stdout="u@e.com\n"),  # user.email
            _make_completed_process(stdout="https://cb.org/o/r.git\n"),  # remote
        ]
        result = preflight_check(tmp_path)
        assert result.ok
        assert result.git_dir == tmp_path / ".git"

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_staged_tracker_files_ok(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Staged tracker files don't cause abort."""
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        mock_env.return_value = {"FORGEJO_TOKEN": "tok"}
        mock_api_base.return_value = "https://codeberg.org/api/v1/repos/o/r"
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),
            _make_completed_process(stdout="dev\n"),
            # Staged tracker file — should NOT abort
            _make_completed_process(
                stdout=".agent/tracker/.ops/.WI-test.ops\n"
            ),
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),
            _make_completed_process(stdout="User\n"),
            _make_completed_process(stdout="u@e.com\n"),
            _make_completed_process(stdout="https://cb.org/o/r.git\n"),
        ]
        result = preflight_check(tmp_path)
        assert result.ok

    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_token_from_env_var(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """FORGEJO_TOKEN from os.environ is accepted."""
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        monkeypatch.setenv("FORGEJO_TOKEN", "envtok")
        mock_env.return_value = {}  # no .env
        mock_api_base.return_value = "https://codeberg.org/api/v1/repos/o/r"
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),
            _make_completed_process(stdout="dev\n"),
            _make_completed_process(stdout=""),
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),
            _make_completed_process(stdout="User\n"),
            _make_completed_process(stdout="u@e.com\n"),
            _make_completed_process(stdout="https://cb.org/o/r.git\n"),
        ]
        result = preflight_check(tmp_path)
        assert result.ok
        assert result.forgejo_token == "envtok"

    @patch("hypergumbo_tracker.sync.validate_all")
    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_validation_failure_blocks_sync(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        mock_validate: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Pre-sync validation catches dangling refs before push."""
        from hypergumbo_tracker.validation import ValidationResult

        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        # Set up tracker directory so validate_all has a target
        tracker_root = tmp_path / ".agent"
        (tracker_root / "tracker" / ".ops").mkdir(parents=True)
        (tracker_root / "tracker-workspace" / ".ops").mkdir(parents=True)

        mock_env.return_value = {"FORGEJO_TOKEN": "tok"}
        mock_api_base.return_value = "https://codeberg.org/api/v1/repos/o/r"
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),  # status — dirty files exist
        ]
        bad_result = ValidationResult()
        bad_result.errors.append(
            "WI-test: dangling parent reference 'INV-short'"
        )
        mock_validate.return_value = bad_result

        result = preflight_check(tmp_path)
        assert not result.ok
        assert "tracker validation failed" in result.error
        assert "dangling parent" in result.error

    @patch("hypergumbo_tracker.sync.validate_all")
    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_validation_many_errors_truncated(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        mock_validate: MagicMock,
        tmp_path: Path,
    ) -> None:
        """When >5 validation errors, message shows truncation count."""
        from hypergumbo_tracker.validation import ValidationResult

        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        tracker_root = tmp_path / ".agent"
        (tracker_root / "tracker" / ".ops").mkdir(parents=True)
        (tracker_root / "tracker-workspace" / ".ops").mkdir(parents=True)

        mock_env.return_value = {"FORGEJO_TOKEN": "tok"}
        mock_api_base.return_value = "https://codeberg.org/api/v1/repos/o/r"
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),
            _make_completed_process(stdout="dev\n"),
            _make_completed_process(stdout=""),
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),
        ]
        bad_result = ValidationResult()
        for i in range(7):
            bad_result.errors.append(f"error-{i}: some problem")
        mock_validate.return_value = bad_result

        result = preflight_check(tmp_path)
        assert not result.ok
        assert "(and 2 more)" in result.error

    @patch("hypergumbo_tracker.sync.validate_all")
    @patch("hypergumbo_tracker.sync._git")
    @patch("hypergumbo_tracker.sync._load_env")
    @patch("hypergumbo_tracker.sync._detect_api_base")
    def test_validation_pass_proceeds(
        self,
        mock_api_base: MagicMock,
        mock_env: MagicMock,
        mock_git: MagicMock,
        mock_validate: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Pre-sync validation passing allows sync to proceed."""
        from hypergumbo_tracker.validation import ValidationResult

        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        tracker_root = tmp_path / ".agent"
        (tracker_root / "tracker" / ".ops").mkdir(parents=True)
        (tracker_root / "tracker-workspace" / ".ops").mkdir(parents=True)

        mock_env.return_value = {"FORGEJO_TOKEN": "tok"}
        mock_api_base.return_value = "https://codeberg.org/api/v1/repos/o/r"
        mock_git.side_effect = [
            _make_completed_process(stdout=str(git_dir)),  # rev-parse
            _make_completed_process(stdout="dev\n"),  # branch
            _make_completed_process(stdout=""),  # diff --cached
            _make_completed_process(
                stdout=" M .agent/tracker/.ops/.WI-test.ops\n"
            ),  # status — dirty files
            _make_completed_process(stdout="User\n"),  # user.name
            _make_completed_process(stdout="u@e.com\n"),  # user.email
            _make_completed_process(stdout="https://cb.org/o/r.git\n"),
        ]
        mock_validate.return_value = ValidationResult()  # no errors

        result = preflight_check(tmp_path)
        assert result.ok


# ---------------------------------------------------------------------------
# TestDoSync
# ---------------------------------------------------------------------------


class TestOpsUnionRestore:
    """Unit tests for the union-restore helpers (INV-dalup).

    These lock the lossless line-union logic for the tracked-modified-reset
    case (which TestDoSync cannot exercise end-to-end because ``checkout HEAD``
    is mocked and does not touch the filesystem) and cover the snapshot/restore
    branches.
    """

    def test_snapshot_captures_files_skips_missing_dir_and_subdir(
        self, tmp_path: Path
    ) -> None:
        ops = tmp_path / ".agent" / "tracker-workspace" / ".ops"
        ops.mkdir(parents=True)
        f = ops / ".WI-x.ops"
        f.write_text("op: a\n")
        (ops / "subdir").mkdir()  # non-file entry must be skipped
        # .agent/tracker/.ops/ deliberately absent → missing-dir branch
        assert _snapshot_ops_files(tmp_path) == {f: "op: a\n"}

    def test_restore_appends_to_reset_file(self, tmp_path: Path) -> None:
        # A tracked file reset to HEAD by checkout, missing a post-snapshot op.
        # Realistic ``- op:`` blocks (each line nonce-stamped, as _serialize_op
        # emits): current holds only create; snapshot holds create + update;
        # restore re-appends the update op WHOLE (keeping its by/actor lines).
        p = tmp_path / ".WI-y.ops"
        create = "- op: create  # aa\n  by: agent  # aa\n  actor: x  # aa\n"
        update = "- op: update  # bb\n  by: agent  # bb\n  set:  # bb\n    status: done  # bb\n"
        p.write_text(create)
        _union_restore_ops({p: create + update})
        restored = p.read_text()
        assert restored == create + update
        assert restored.count("op: update") == 1
        assert restored.count("by: agent") == 2  # update op's by/actor not stripped

    def test_restore_does_not_rewrite_unchanged_file(
        self, tmp_path: Path
    ) -> None:
        p = tmp_path / ".WI-z.ops"
        create = "- op: create  # aa\n  by: agent  # aa\n"
        update = "- op: update  # bb\n  set:  # bb\n    status: done  # bb\n"
        full = create + update
        p.write_text(full)
        before = p.stat().st_mtime_ns
        _union_restore_ops({p: create})  # backup ⊆ current → no write
        assert p.read_text() == full
        assert p.stat().st_mtime_ns == before

    def test_restore_recreates_unlinked_file(self, tmp_path: Path) -> None:
        p = tmp_path / "nested" / ".WI-new.ops"  # parent created on demand
        _union_restore_ops({p: "op: add WI-new\n"})
        assert p.read_text() == "op: add WI-new\n"


def test_stage_tracker_ops_additive_keeps_oplog_missing_from_worktree(
    tmp_path: Path,
) -> None:
    """Behavioral guard (real git, INV-lovih): seed the temp index from a base
    tree that holds an op-log, then stage a working tree that is MISSING it.
    The op-log must survive in the written tree (never staged for deletion)
    while a newly-added op-log is still included. A plain ``git add`` would
    drop the missing file; ``_stage_tracker_ops_additive`` (``--ignore-removal``)
    preserves it. This is the data-loss scenario being guarded: origin/dev
    holds the op-logs, a stale working tree does not, and a plain add would
    record their absence as a deletion (WI-vojik, WI-durub)."""
    from hypergumbo_tracker.sync import _git, _stage_tracker_ops_additive

    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "a@b.c")
    _git(tmp_path, "config", "user.name", "Test")
    # Both _TRACKER_PATHS dirs exist in a real repo; populate both so the add
    # pathspec matches cleanly.
    for rel in (".agent/tracker/.ops", ".agent/tracker-workspace/.ops"):
        d = tmp_path / rel
        d.mkdir(parents=True)
        (d / ".keep.ops").write_text("op: seed\nnonce: seed\n")
    ops = tmp_path / ".agent" / "tracker-workspace" / ".ops"
    (ops / ".WI-keep.ops").write_text("op: create\nnonce: keep\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    base = _git(tmp_path, "rev-parse", "HEAD").stdout.strip()

    # Stale/incomplete working tree: the committed op-log is GONE; a new one
    # appears (the WI-vojik / WI-durub loss scenario).
    (ops / ".WI-keep.ops").unlink()
    (ops / ".WI-new.ops").write_text("op: create\nnonce: new\n")

    idx_env = {"GIT_INDEX_FILE": str(tmp_path / ".git" / "tmp-sync-index")}
    _git(tmp_path, "read-tree", base, env=idx_env)
    _stage_tracker_ops_additive(tmp_path, idx_env)
    tree = _git(tmp_path, "write-tree", env=idx_env).stdout.strip()
    listing = _git(tmp_path, "ls-tree", "-r", "--name-only", tree).stdout

    assert ".WI-keep.ops" in listing, (
        "op-log absent from the working tree must survive the sync (INV-lovih)"
    )
    assert ".WI-new.ops" in listing, "newly-added op-log must still be staged"


class TestDoSync:
    """Tests for do_sync — full workflow with all externals mocked.

    The plumbing call sequence is:
      fetch, rev-parse, read-tree, add, write-tree, diff --numstat,
      config user.name, config user.email, commit-tree, update-ref,
      push, ..., then cleanup (fetch, checkout HEAD --, ls-files --others,
      merge --ff-only, branch -D)

    Note: init_sync_log is auto-mocked via the fixture below to prevent
    file I/O during tests (creating .agent/.sync-logs/ in tmp_path).
    """

    @pytest.fixture(autouse=True)
    def _mock_init_sync_log(self) -> Any:
        with patch("hypergumbo_tracker.sync.init_sync_log"):
            yield

    @staticmethod
    def _plumbing_setup() -> list[Any]:
        """Return git mock side_effect entries for the 9 plumbing setup calls."""
        return [
            _make_completed_process(),                       # fetch
            _make_completed_process(stdout="abc123\n"),       # rev-parse
            _make_completed_process(),                       # read-tree
            _make_completed_process(),                       # add
            _make_completed_process(stdout="tree456\n"),      # write-tree
            _make_completed_process(
                stdout="12\t0\t.agent/tracker/.ops/.WI-test.ops\n"
            ),  # diff --numstat (op count for title)
            _make_completed_process(stdout="Test User\n"),    # config user.name
            _make_completed_process(stdout="t@e.com\n"),      # config user.email
            _make_completed_process(stdout="commit789\n"),    # commit-tree
            _make_completed_process(),                       # update-ref
        ]

    @staticmethod
    def _rebase_check_no_diverge() -> list[Any]:
        """Return git mock entries for post-CI rebase check (no divergence)."""
        return [
            _make_completed_process(),                       # fetch (re-fetch)
            _make_completed_process(stdout="abc123\n"),       # rev-parse (same base)
        ]

    @staticmethod
    def _rebase_check_diverged() -> list[Any]:
        """Return git mock entries for post-CI rebase check (dev diverged).

        Returns entries for: fetch, rev-parse (new base), read-tree,
        add, write-tree, commit-tree, update-ref, force-push.
        """
        return [
            _make_completed_process(),                          # fetch (re-fetch)
            _make_completed_process(stdout="newbase999\n"),      # rev-parse (diverged!)
            _make_completed_process(),                          # read-tree (new base)
            _make_completed_process(),                          # add (stage ops)
            _make_completed_process(stdout="newtree111\n"),      # write-tree
            _make_completed_process(stdout="newcommit222\n"),    # commit-tree
            _make_completed_process(),                          # update-ref
            _make_completed_process(),                          # force-push
        ]

    @staticmethod
    def _cleanup(on_base_branch: bool = True) -> list[Any]:
        """Return git mock side_effect entries for cleanup calls.

        When on_base_branch is True (default, matching _make_preflight's
        original_branch="dev"), includes the checkout/ls-files/merge
        calls that absorb synced ops files into the local branch.
        """
        entries = [
            _make_completed_process(),  # fetch (update remote tracking ref)
        ]
        if on_base_branch:
            entries.extend([
                _make_completed_process(),  # checkout HEAD -- (reset tracked)
                _make_completed_process(stdout=""),  # ls-files --others (none)
                _make_completed_process(),  # merge --ff-only origin/dev
            ])
        entries.append(
            _make_completed_process(),  # branch -D
        )
        return entries

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_staging_uses_ignore_removal_so_sync_never_deletes_oplogs(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """The sync seeds its temp index from origin/dev's tree
        (which holds every item's append-only op-log) then stages the
        working-tree ops. A plain ``git add -- <ops dirs>`` reconciles the
        index to the working tree and therefore stages a DELETION for any
        op-log absent from a stale/incomplete working tree (local dev behind
        origin, files dropped by an intervening checkout) — silently dropping
        those items from the synced corpus. Every staging ``add`` must carry
        ``--ignore-removal`` so the sync is additive-only with respect to
        op-log files (INV-lovih)."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        do_sync(repo_root=tmp_path, preflight=pre)

        # Every staging `add` (positional `add` with a `--` pathspec
        # separator) must be additive-only.
        add_calls = [
            c for c in mock_git.call_args_list
            if "add" in c[0] and "--" in c[0]
        ]
        assert add_calls, "expected at least one staging `git add` call"
        for c in add_calls:
            assert "--ignore-removal" in c[0], (
                f"staging add must use --ignore-removal (INV-lovih); got {c[0]}"
            )

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._delete_remote_branch")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._create_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_poll_ci_receives_preflight_backend(
        self,
        mock_git: MagicMock,
        mock_create: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_delete: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """do_sync threads preflight.backend into _poll_ci, so CI polling
        applies the backend's own status semantics.

        Uses the GitHub write path: create-PR + the path-scoped ff-only cleanup.
        """
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(
            tmp_path,
            backend="github",
            api_base="https://api.github.com/repos/o/r",
        )
        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ]
        mock_create.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True
        mock_delete.return_value = True

        do_sync(repo_root=tmp_path, preflight=pre)

        assert mock_poll.call_args.kwargs["backend"] == "github"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_happy_path(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)

        assert result.success
        assert result.pr_number == 42
        assert result.files_synced == 1
        assert result.exit_code == 0
        assert "pulls/42" in result.pr_url

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._delete_remote_branch")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._create_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_github_backend_full_write_path(
        self,
        mock_git: MagicMock,
        mock_create: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_delete: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """GitHub backend: normal-branch push, POST-create PR, PUT-merge,
        delete remote branch, github.com PR URL, and the SAME path-scoped
        ff-only cleanup as Forgejo (no whole-tree reset — preserves non-ops
        working-tree edits)."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(
            tmp_path,
            backend="github",
            api_base="https://api.github.com/repos/iterabloom/hypergumbo",
        )

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push (normal branch)
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ]
        mock_create.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True
        mock_delete.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)

        assert result.success
        assert result.pr_number == 42
        assert result.exit_code == 0
        # GitHub web PR URL (singular /pull/, github.com host — not the API host).
        assert result.pr_url == (
            "https://github.com/iterabloom/hypergumbo/pull/42"
        )

        # The push used a normal branch refspec (refs/heads:refs/heads), NOT
        # AGit refs/for, and carried no -o push options.
        push_call = next(
            c for c in mock_git.call_args_list if "push" in c[0]
        )
        push_ref = next(
            a for a in push_call[0]
            if isinstance(a, str) and a.startswith("refs/heads/")
        )
        assert ":refs/heads/" in push_ref
        assert "refs/for/" not in push_ref
        assert "-o" not in push_call[0]

        # The PR was created via _create_pr (not discovered via _find_open_pr).
        assert mock_create.call_args.kwargs["head"] == (
            "tracker-sync/20260218-120000"
        )
        assert mock_create.call_args.kwargs["base"] == "dev"

        # The merge threaded backend="github".
        assert mock_merge.call_args.kwargs["backend"] == "github"

        # The remote branch was deleted after merge.
        mock_delete.assert_called_once()
        assert mock_delete.call_args[0][2] == "tracker-sync/20260218-120000"

        # Cleanup uses the path-scoped ff-only dance (checkout HEAD -- ops,
        # ls-files, merge --ff-only), NOT a whole-tree reset --hard — so
        # unstaged non-ops working-tree edits are preserved (data-loss guard).
        assert any(
            "merge" in c[0] and "--ff-only" in c[0]
            for c in mock_git.call_args_list
        )
        assert not any(
            "reset" in c[0] and "--hard" in c[0]
            for c in mock_git.call_args_list
        )
        # The cleanup checkout is scoped to the ops dirs (has a `--` pathspec
        # separator + the ops paths) — never a bare whole-tree checkout that
        # could revert a non-ops edit.
        checkout_call = next(
            c for c in mock_git.call_args_list if "checkout" in c[0]
        )
        assert "--" in checkout_call[0]
        assert ".agent/tracker/.ops/" in checkout_call[0]

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_recover_disabled_marker_spans_all_git_ops(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """The recovery-suppression LOCK is held during every git call and
        released afterwards.

        Without it, the reference-transaction hook restores a
        journalled-but-uncommitted op as an untracked file during do_sync's
        fetch and then aborts its own ``merge --ff-only`` reconciliation. The
        suppression must therefore cover ALL of do_sync's git operations (the
        try body AND the finally cleanup ff) and never leak past the call.

        This asserts the LOCK, not the file: a file's presence cannot say
        whether anyone still owns it, so a SIGKILLed run that leaves the file
        behind would keep self-healing off, and an existence check would pass
        just as happily against that defect (WI-gokuv).
        """
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)
        marker = pre.git_dir / "tracker-recover-disabled"

        results = iter([
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ])
        marker_seen: list[bool] = []

        def _git_side(*_args: Any, **_kwargs: Any) -> Any:
            marker_seen.append(_flock_is_held(marker))
            return next(results)

        mock_git.side_effect = _git_side
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        assert not marker.exists()  # absent before
        do_sync(repo_root=tmp_path, preflight=pre)

        assert marker_seen, "expected do_sync to make git calls"
        assert all(marker_seen), (
            "the recovery-suppression lock must be HELD during EVERY git call "
            f"(saw {marker_seen.count(False)} call(s) without it)"
        )
        assert not marker.exists(), "lock must be released after do_sync"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_recover_disabled_marker_not_clobbered_when_preexisting(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """A lock held by an OUTER caller (auto-pr) survives do_sync.

        do_sync releases only a lock it took itself; otherwise a nested
        invocation -- auto-pr's post-merge ``tracker discuss`` can trigger one --
        would re-enable the recovery hooks while the outer git operation is
        still running.

        The outer caller is simulated by actually TAKING the lock, not by
        touching the file: a touched file is not a held lock, and treating the
        two as equivalent would make a leaked marker undetectable (WI-gokuv).
        """
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)
        marker = pre.git_dir / "tracker-recover-disabled"
        outer = RecoverSuppressionLock(pre.git_dir)
        assert outer.try_acquire(), "test precondition: lock must start free"

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        do_sync(repo_root=tmp_path, preflight=pre)

        assert marker.exists(), (
            "do_sync must not release a suppression lock it did not take"
        )
        assert _flock_is_held(marker), (
            "the OUTER holder's lock must still be held after do_sync returns"
        )
        outer.release()

        # Gate file should be cleaned up
        assert not (tmp_path / ".git" / "TRACKER_SYNC_PENDING").exists()
        # Temp index should be cleaned up
        assert not (tmp_path / ".git" / "tmp-sync-index").exists()

        # Cleanup: fetch, checkout, ls-files, ff-only merge, branch -D
        cleanup_calls = mock_git.call_args_list[-5:]
        assert "fetch" in cleanup_calls[0][0]
        assert "checkout" in cleanup_calls[1][0]
        assert "ls-files" in cleanup_calls[2][0]
        merge_args = cleanup_calls[3][0]
        assert "merge" in merge_args
        assert "--ff-only" in merge_args

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_post_snapshot_untracked_ops_survives_cleanup(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """A new ops file created in the git-add -> cleanup race window must
        NOT be destroyed by the untracked-ops unlink (INV-dalup).

        The cleanup deletes every file ``ls-files --others`` reports, then
        ff-merges. A new item created after the snapshot is untracked and is
        absent from the sync commit, so the ff-merge cannot restore it and the
        unlink alone would lose it silently (WI-dilab). The union-restore must snapshot the file before the unlink and recreate
        it afterward.
        """
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        ops_dir = tmp_path / ".agent" / "tracker-workspace" / ".ops"
        ops_dir.mkdir(parents=True, exist_ok=True)
        race_ops = ops_dir / ".WI-raceitem.ops"
        race_content = "op: add WI-raceitem\nop: set status todo\n"
        race_ops.write_text(race_content)
        rel = ".agent/tracker-workspace/.ops/.WI-raceitem.ops"

        cleanup = [
            _make_completed_process(),                  # fetch
            _make_completed_process(),                  # checkout HEAD --
            _make_completed_process(stdout=rel + "\n"),  # ls-files --others
            _make_completed_process(),                  # merge --ff-only
            _make_completed_process(),                  # branch -D
        ]
        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *cleanup,
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)

        assert result.success
        assert race_ops.exists(), (
            "post-snapshot untracked ops file was destroyed by cleanup"
        )
        assert race_ops.read_text() == race_content

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_pushes_rich_varied_title(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """The push title and the PR-lookup title carry the rich, varied
        format (count + ops + item IDs) — distinct and informative per sync —
        not a fixed ``tracker: sync N file(s)`` template."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(
            tmp_path,
            changed_files=[
                ".agent/tracker/.ops/.WI-test.ops",
                ".agent/tracker/.ops/.INV-luhur-davag.ops",
            ],
        )

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success

        expected_title = "tracker: 2 files (12 ops) — WI-test, INV-luhur"
        # The PR lookup is given the same varied title (AGit-flow fallback).
        assert mock_find_pr.call_args.kwargs["title"] == expected_title
        # The push carries it via the -o title= option.
        push_call = next(
            c for c in mock_git.call_args_list if "push" in c[0]
        )
        assert f"title={expected_title}" in push_call[0]
        # And the commit subject matches (sign-off trailer appended).
        commit_call = next(
            c for c in mock_git.call_args_list if "commit-tree" in c[0]
        )
        commit_args = commit_call[0]
        msg = commit_args[list(commit_args).index("-m") + 1]
        assert msg.startswith(expected_title)
        assert "Signed-off-by:" in msg
        # The fixed count-only template must not appear anywhere.
        assert "tracker: sync 2 file(s)" not in msg

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_no_ff_merge_on_feature_branch(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """When syncing from a feature branch, skip the ff-only merge."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path, original_branch="feat/something")

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(on_base_branch=False),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success

        # No merge --ff-only call in cleanup (only fetch + branch -D)
        cleanup_calls = mock_git.call_args_list[-2:]
        for git_call in cleanup_calls:
            git_args = git_call[0]
            assert "merge" not in git_args, (
                f"Should not merge on feature branch, got: {git_args}"
            )

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_untracked_ops_unlinked_then_union_restored(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Untracked ops files are unlinked before the ff-only merge (so git
        won't refuse to overwrite them), then union-restored by the cleanup
        guard (INV-dalup) so no ops content is lost.

        In production the ff-only merge re-materializes a *synced* ops file as
        tracked, and the union-restore is a no-op for it (current == snapshot).
        Here the merge is mocked (a no-op), so the union-restore is what
        re-creates the file — which is precisely the protection a post-snapshot
        new item relies on.
        """
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        ops_file = ".agent/tracker/.ops/.WI-test.ops"
        pre = _make_preflight(tmp_path, changed_files=[ops_file])

        # Create the ops file on disk so unlink() actually fires
        ops_path = tmp_path / ops_file
        ops_path.parent.mkdir(parents=True, exist_ok=True)
        ops_path.write_text("some ops data\n")

        # Custom cleanup: ls-files returns the untracked file path
        cleanup_with_untracked = [
            _make_completed_process(),  # fetch
            _make_completed_process(),  # checkout HEAD --
            _make_completed_process(stdout=f"{ops_file}\n"),  # ls-files
            _make_completed_process(),  # merge --ff-only
            _make_completed_process(),  # branch -D
        ]

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *cleanup_with_untracked,
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success

        # The cleanup still issued the untracked-ops removal step…
        cleanup_calls = mock_git.call_args_list[-5:]
        assert "ls-files" in cleanup_calls[2][0]
        # …but the union-restore (INV-dalup) re-applies the snapshot afterward, so
        # the ops content survives rather than being silently destroyed.
        assert ops_path.exists(), (
            "Ops file must be union-restored after the cleanup unlink"
        )
        assert ops_path.read_text() == "some ops data\n"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_commit_disables_gpg_signing(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Tracker sync commits bypass GPG signing to avoid passphrase prompts."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success

        # Find the commit-tree call (9th git call, index 8 — the numstat
        # call for the title sits between write-tree and config user.name)
        commit_call = mock_git.call_args_list[8]
        commit_args = commit_call[0]  # positional args
        # Should include -c commit.gpgSign=false before "commit-tree"
        assert "-c" in commit_args
        assert "commit.gpgSign=false" in commit_args

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._git")
    def test_rev_parse_failure(
        self,
        mock_git: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            _make_completed_process(),  # fetch
            _make_completed_process(
                returncode=1, stderr="unknown revision"
            ),  # rev-parse fails
            *self._cleanup(),
        ]

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert "cannot resolve" in result.error

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._git")
    def test_commit_tree_failure(
        self,
        mock_git: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            _make_completed_process(),                       # fetch
            _make_completed_process(stdout="abc123\n"),       # rev-parse
            _make_completed_process(),                       # read-tree
            _make_completed_process(),                       # add
            _make_completed_process(stdout="tree456\n"),      # write-tree
            _make_completed_process(
                stdout="12\t0\t.agent/tracker/.ops/.WI-test.ops\n"
            ),  # diff --numstat (op count for title)
            _make_completed_process(stdout="Test User\n"),    # config user.name
            _make_completed_process(stdout="t@e.com\n"),      # config user.email
            _make_completed_process(
                returncode=1, stderr="bad tree object"
            ),  # commit-tree fails
            *self._cleanup(),
        ]

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert "commit-tree failed" in result.error

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._git")
    def test_push_failure_with_retries(
        self,
        mock_git: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            # 3 push failures
            _make_completed_process(returncode=1),
            _make_completed_process(returncode=1),
            _make_completed_process(returncode=1),
            *self._cleanup(),
        ]

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert "push failed" in result.error

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_pr_not_found(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._cleanup(),
        ]
        mock_find_pr.return_value = None

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert "could not find" in result.error

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_ci_failure(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "failure"

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert result.pr_number == 42
        assert result.exit_code == 1

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_ci_timeout(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "timeout"

        result = do_sync(
            repo_root=tmp_path, preflight=pre, ci_timeout=300
        )
        assert not result.success
        assert result.exit_code == 2
        assert "timed out" in result.error

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_merge_failure_after_retries(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = False

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert "merge failed after retries" in result.error
        # Should have retried 6 times
        assert mock_merge.call_count == 6

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_merge_succeeds_on_retry(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Merge fails initially (status checks not ready), succeeds on retry."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        # Fail twice, succeed on third attempt
        mock_merge.side_effect = [False, False, True]

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success
        assert result.pr_number == 42
        assert mock_merge.call_count == 3

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_gate_file_cleanup_on_error(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Gate file is removed even when sync fails."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "failure"

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert not (tmp_path / ".git" / "TRACKER_SYNC_PENDING").exists()

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._git")
    def test_push_failure_no_branch_restore_needed(
        self,
        mock_git: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Push failure needs no ops restore.

        The plumbing approach builds the sync commit without leaving the
        original branch, so ops files remain in the working tree.
        """
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            # 3 push failures
            _make_completed_process(returncode=1),
            _make_completed_process(returncode=1),
            _make_completed_process(returncode=1),
            *self._cleanup(),
        ]

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert "push failed" in result.error

        # Verify no branch-switching checkout calls.  The cleanup phase
        # uses ``checkout HEAD -- <paths>`` to reset ops file content
        # (not switch branches), which is fine.
        all_calls = mock_git.call_args_list
        branch_checkout_calls = [
            c for c in all_calls
            if len(c[0]) >= 2
            and c[0][1] == "checkout"
            and "HEAD" not in c[0]
        ]
        assert len(branch_checkout_calls) == 0, (
            f"Expected no branch checkout calls, got "
            f"{len(branch_checkout_calls)}. "
            f"All calls: {[c[0] for c in all_calls]}"
        )

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._git")
    def test_push_failure_preserves_local_ops_files(
        self,
        mock_git: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Local ops files survive a failed sync (WI-lufal).

        When ``do_sync`` fails before the PR is merged (here: push fails
        all 3 attempts), the cleanup in the ``finally`` block must NOT
        wipe local ops files. Run unconditionally, the destructive
        cleanup would revert modified ops (`git checkout HEAD -- .ops/`)
        and delete untracked ops (``ls-files --others`` + ``unlink()``),
        silently dropping every mutation in the in-flight batch
        (including new-item ADD ops).

        Repro shape: place a real untracked ops file in the working
        tree, fail the push, and verify the file still exists at the
        end of the sync attempt. The destructive cleanup is gated on
        an actual successful merge.
        """
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()

        ops_file = ".agent/tracker/.ops/.WI-lufal-test.ops"
        ops_path = tmp_path / ops_file
        ops_path.parent.mkdir(parents=True, exist_ok=True)
        ops_content = "ADD WI-lufal-test {payload}\n"
        ops_path.write_text(ops_content)

        pre = _make_preflight(tmp_path, changed_files=[ops_file])

        # Plumbing setup succeeds, all 3 push attempts fail. The
        # finally-block cleanup follows. Provide enough mock entries
        # for the *successful*-path cleanup (fetch + checkout + ls-files
        # returning our untracked ops path + ff-merge + branch -D) so a
        # buggy implementation that DOES run the destructive block has
        # the mocks it needs to actually call ``unlink()``.
        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(returncode=1),  # push attempt 1
            _make_completed_process(returncode=1),  # push attempt 2
            _make_completed_process(returncode=1),  # push attempt 3
            _make_completed_process(),                       # fetch
            _make_completed_process(),                       # checkout HEAD --
            _make_completed_process(stdout=f"{ops_file}\n"),  # ls-files --others
            _make_completed_process(),                       # merge --ff-only
            _make_completed_process(),                       # branch -D
        ]

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert "push failed" in result.error

        # The ops file MUST still be on disk with its original content.
        # An unconditional destructive cleanup branch would have deleted it
        # via ``unlink()``.
        assert ops_path.exists(), (
            f"Ops file {ops_file} was wiped by failed-sync cleanup. "
            "Local ops must survive when the sync PR was never merged."
        )
        assert ops_path.read_text() == ops_content, (
            "Ops file content was reverted by failed-sync cleanup."
        )

        # No destructive cleanup calls should have fired. The git call
        # log should NOT contain ``checkout HEAD --`` (reset), an
        # ``ls-files --others`` lookup, or an ``--ff-only`` merge —
        # these are only safe after a successful merge propagated the
        # ops to remote.
        all_calls = mock_git.call_args_list
        for git_call in all_calls:
            args = git_call[0]
            # ``checkout HEAD -- <ops paths>`` — destructive reset
            if (
                len(args) >= 3
                and args[1] == "checkout"
                and args[2] == "HEAD"
            ):
                pytest.fail(
                    f"Unexpected destructive checkout on failed sync: {args}"
                )
            # ``ls-files --others`` — drives the untracked unlink loop
            if (
                len(args) >= 3
                and args[1] == "ls-files"
                and "--others" in args
            ):
                pytest.fail(
                    f"Unexpected untracked-ops scan on failed sync: {args}"
                )
            # ``merge --ff-only`` — would advance HEAD past unsynced ops
            if (
                len(args) >= 3
                and args[1] == "merge"
                and "--ff-only" in args
            ):
                pytest.fail(
                    f"Unexpected ff-merge on failed sync: {args}"
                )

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._git")
    def test_push_retry_then_success(
        self,
        mock_git: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Push succeeds on second attempt."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        with (
            patch("hypergumbo_tracker.sync._find_open_pr") as mock_find,
            patch("hypergumbo_tracker.sync._poll_ci") as mock_poll,
            patch("hypergumbo_tracker.sync._merge_pr") as mock_merge,
        ):
            mock_git.side_effect = [
                *self._plumbing_setup(),
                _make_completed_process(returncode=1),  # push attempt 1
                _make_completed_process(),  # push attempt 2 succeeds
                *self._rebase_check_no_diverge(),
                *self._cleanup(),
            ]
            mock_find.return_value = (42, "sha123")
            mock_poll.return_value = "success"
            mock_merge.return_value = True

            result = do_sync(repo_root=tmp_path, preflight=pre)
            assert result.success

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_sync_branches_from_origin_dev(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Sync commit is parented on origin/dev, not the current branch.

        Tracker sync PRs must only contain ops diffs, not feature branch
        code.
        """
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success

        # Verify commit-tree uses origin/dev SHA as parent
        commit_tree_call = mock_git.call_args_list[8]
        args = commit_tree_call[0]
        assert "commit-tree" in args
        assert "-p" in args
        p_idx = args.index("-p")
        assert args[p_idx + 1] == "abc123"  # base SHA from rev-parse

        # Verify push uses explicit ref, not HEAD
        push_call = mock_git.call_args_list[10]
        push_args = push_call[0]
        push_ref = [
            a for a in push_args
            if isinstance(a, str) and "refs/heads/" in a and "refs/for/" in a
        ]
        assert len(push_ref) == 1, f"Expected explicit push ref, got: {push_args}"

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._git")
    def test_read_tree_failure(
        self,
        mock_git: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            _make_completed_process(),                   # fetch
            _make_completed_process(stdout="abc123\n"),   # rev-parse
            _make_completed_process(
                returncode=1, stderr="not a tree"
            ),  # read-tree fails
            *self._cleanup(),
        ]

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert "read-tree failed" in result.error

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._git")
    def test_write_tree_failure(
        self,
        mock_git: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            _make_completed_process(),                   # fetch
            _make_completed_process(stdout="abc123\n"),   # rev-parse
            _make_completed_process(),                   # read-tree
            _make_completed_process(),                   # add
            _make_completed_process(
                returncode=1, stderr="cannot write"
            ),  # write-tree fails
            *self._cleanup(),
        ]

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert "write-tree failed" in result.error

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._git")
    def test_update_ref_failure(
        self,
        mock_git: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            _make_completed_process(),                       # fetch
            _make_completed_process(stdout="abc123\n"),       # rev-parse
            _make_completed_process(),                       # read-tree
            _make_completed_process(),                       # add
            _make_completed_process(stdout="tree456\n"),      # write-tree
            _make_completed_process(
                stdout="12\t0\t.agent/tracker/.ops/.WI-test.ops\n"
            ),  # diff --numstat (op count for title)
            _make_completed_process(stdout="Test User\n"),    # config user.name
            _make_completed_process(stdout="t@e.com\n"),      # config user.email
            _make_completed_process(stdout="commit789\n"),    # commit-tree
            _make_completed_process(
                returncode=1, stderr="ref locked"
            ),  # update-ref fails
            *self._cleanup(),
        ]

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert not result.success
        assert "update-ref failed" in result.error

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_tmp_index_cleanup(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """Temporary index file is cleaned up after sync."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        # Create the temp index file to verify cleanup
        tmp_index = tmp_path / ".git" / "tmp-sync-index"
        tmp_index.write_text("fake index")

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success
        assert not tmp_index.exists()

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_rebase_when_dev_diverges(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """When dev advances during CI, sync rebases the commit before merging."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_diverged(),
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success
        assert result.pr_number == 42

        # Verify the rebase sequence happened:
        # After push (index 10 — the numstat call for the title shifts the
        # initial plumbing by one), we expect:
        #   11: fetch (re-fetch)
        #   12: rev-parse (returns newbase999)
        #   13: read-tree (new base)
        #   14: add (stage ops)
        #   15: write-tree
        #   16: commit-tree
        #   17: update-ref
        #   18: force-push
        calls = mock_git.call_args_list

        # rev-parse after CI should return new base
        rebase_rev = calls[12]
        assert "rev-parse" in rebase_rev[0]

        # The rebased commit-tree should use new base as parent
        rebase_commit = calls[16]
        commit_args = rebase_commit[0]
        assert "commit-tree" in commit_args
        assert "-p" in commit_args
        p_idx = list(commit_args).index("-p")
        assert commit_args[p_idx + 1] == "newbase999"

        # Force-push should be present
        force_push_call = calls[18]
        assert "--force" in force_push_call[0]

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_rebase_read_tree_failure_skips_rebase(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """If read-tree fails during rebase, skip rebase and try merge anyway."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            # Rebase check: dev diverged but read-tree fails
            _make_completed_process(),                          # fetch
            _make_completed_process(stdout="newbase999\n"),      # rev-parse
            _make_completed_process(returncode=1),              # read-tree FAILS
            # Falls through to merge attempt without rebasing
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        # Should still succeed if merge works despite stale base
        assert result.success

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_rebase_fetch_failure_uses_old_base(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """If re-fetch fails, rev-parse returns old base, no rebase needed."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            # Rebase check: fetch fails, rev-parse returns same base
            _make_completed_process(returncode=1),              # fetch FAILS
            _make_completed_process(stdout="abc123\n"),           # rev-parse (same)
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_rebase_rev_parse_failure_uses_old_base(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """If rev-parse fails after CI, fall back to old base (no rebase)."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            # Rebase check: fetch ok but rev-parse fails
            _make_completed_process(),                              # fetch
            _make_completed_process(returncode=1, stderr="err"),    # rev-parse FAILS
            *self._cleanup(),
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success


# ---------------------------------------------------------------------------
# TestCmdSync
# ---------------------------------------------------------------------------


class TestCmdSync:
    """Tests for the CLI handler _cmd_sync via main()."""

    @patch("hypergumbo_tracker.sync._git")
    def test_dry_run(
        self,
        mock_git: MagicMock,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from hypergumbo_tracker.cli import main

        git_dir = tmp_path / ".git"
        git_dir.mkdir()

        # Mock repo_root discovery
        with patch(
            "hypergumbo_tracker.sync.preflight_check"
        ) as mock_pre:
            mock_pre.return_value = PreflightResult(
                ok=True,
                repo_root=tmp_path,
                git_dir=git_dir,
                original_branch="dev",
                changed_files=[".agent/tracker/.ops/.WI-test.ops"],
            )
            # Mock the subprocess call for --show-toplevel
            mock_git.return_value = _make_completed_process(
                stdout=str(tmp_path)
            )
            with patch("subprocess.run") as mock_subproc:
                mock_subproc.return_value = _make_completed_process(
                    stdout=str(tmp_path)
                )
                with pytest.raises(SystemExit) as exc_info:
                    main(["sync", "--dry-run"])

        assert exc_info.value.code == 0
        captured = capsys.readouterr()
        assert "would sync" in captured.out
        assert "WI-test" in captured.out

    @patch("subprocess.run")
    def test_nothing_to_sync(
        self,
        mock_subproc: MagicMock,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from hypergumbo_tracker.cli import main

        mock_subproc.return_value = _make_completed_process(
            stdout=str(tmp_path)
        )

        with patch(
            "hypergumbo_tracker.sync.preflight_check"
        ) as mock_pre:
            mock_pre.return_value = PreflightResult(
                ok=True,
                repo_root=tmp_path,
                git_dir=tmp_path / ".git",
                original_branch="dev",
                changed_files=[],
            )
            with pytest.raises(SystemExit) as exc_info:
                main(["sync"])

        assert exc_info.value.code == 0
        captured = capsys.readouterr()
        assert "nothing to sync" in captured.out

    @patch("subprocess.run")
    def test_preflight_error(
        self,
        mock_subproc: MagicMock,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from hypergumbo_tracker.cli import main

        mock_subproc.return_value = _make_completed_process(
            stdout=str(tmp_path)
        )

        with patch(
            "hypergumbo_tracker.sync.preflight_check"
        ) as mock_pre:
            mock_pre.return_value = PreflightResult(
                ok=False, error="a pull request is in flight"
            )
            with pytest.raises(SystemExit) as exc_info:
                main(["sync"])

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "a pull request is in flight" in captured.err

    @patch("subprocess.run")
    def test_sync_success(
        self,
        mock_subproc: MagicMock,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from hypergumbo_tracker.cli import main

        mock_subproc.return_value = _make_completed_process(
            stdout=str(tmp_path)
        )

        with (
            patch("hypergumbo_tracker.sync.preflight_check") as mock_pre,
            patch("hypergumbo_tracker.sync.do_sync") as mock_sync,
        ):
            mock_pre.return_value = PreflightResult(
                ok=True,
                repo_root=tmp_path,
                git_dir=tmp_path / ".git",
                original_branch="dev",
                changed_files=[".agent/tracker/.ops/.WI-test.ops"],
                api_base="https://codeberg.org/api/v1/repos/o/r",
                forgejo_user="user",
                forgejo_token="tok",
            )
            mock_sync.return_value = SyncResult(
                success=True,
                pr_number=42,
                pr_url="https://codeberg.org/o/r/pulls/42",
                files_synced=1,
                exit_code=0,
            )
            with pytest.raises(SystemExit) as exc_info:
                main(["sync"])

        assert exc_info.value.code == 0
        captured = capsys.readouterr()
        assert "synced 1 file(s)" in captured.out

    @patch("subprocess.run")
    def test_sync_failure(
        self,
        mock_subproc: MagicMock,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from hypergumbo_tracker.cli import main

        mock_subproc.return_value = _make_completed_process(
            stdout=str(tmp_path)
        )

        with (
            patch("hypergumbo_tracker.sync.preflight_check") as mock_pre,
            patch("hypergumbo_tracker.sync.do_sync") as mock_sync,
        ):
            mock_pre.return_value = PreflightResult(
                ok=True,
                repo_root=tmp_path,
                git_dir=tmp_path / ".git",
                original_branch="dev",
                changed_files=[".agent/tracker/.ops/.WI-test.ops"],
                api_base="https://codeberg.org/api/v1/repos/o/r",
                forgejo_user="user",
                forgejo_token="tok",
            )
            mock_sync.return_value = SyncResult(
                success=False,
                error="CI failed",
                exit_code=1,
            )
            with pytest.raises(SystemExit) as exc_info:
                main(["sync"])

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "CI failed" in captured.err

    @patch("subprocess.run")
    def test_sync_with_custom_args(
        self,
        mock_subproc: MagicMock,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Verify --base-branch and --timeout are passed through."""
        from hypergumbo_tracker.cli import main

        mock_subproc.return_value = _make_completed_process(
            stdout=str(tmp_path)
        )

        with (
            patch("hypergumbo_tracker.sync.preflight_check") as mock_pre,
            patch("hypergumbo_tracker.sync.do_sync") as mock_sync,
        ):
            mock_pre.return_value = PreflightResult(
                ok=True,
                repo_root=tmp_path,
                git_dir=tmp_path / ".git",
                original_branch="dev",
                changed_files=[".agent/tracker/.ops/.WI-test.ops"],
                api_base="https://codeberg.org/api/v1/repos/o/r",
                forgejo_user="user",
                forgejo_token="tok",
            )
            mock_sync.return_value = SyncResult(
                success=True, pr_number=1, files_synced=1, exit_code=0
            )
            with pytest.raises(SystemExit):
                main(
                    ["sync", "--base-branch", "main", "--timeout", "600"]
                )

            # Verify args passed to do_sync
            call_kwargs = mock_sync.call_args
            assert call_kwargs.kwargs["base_branch"] == "main"
            assert call_kwargs.kwargs["ci_timeout"] == 600


# ---------------------------------------------------------------------------
# TestSumAddedLines
# ---------------------------------------------------------------------------


class TestSumAddedLines:
    """Tests for _sum_added_lines — git diff --numstat parser."""

    def test_normal_output(self) -> None:
        output = "10\t5\t.agent/tracker/.ops/.WI-a.ops\n3\t0\t.agent/tracker/.ops/.WI-b.ops\n"
        assert _sum_added_lines(output) == 13

    def test_empty_output(self) -> None:
        assert _sum_added_lines("") == 0

    def test_binary_file_skipped(self) -> None:
        output = "-\t-\tbinary_file.bin\n5\t2\tnormal.txt\n"
        assert _sum_added_lines(output) == 5

    def test_malformed_input(self) -> None:
        output = "not a number\t0\tfile.txt\nok\n"
        assert _sum_added_lines(output) == 0

    def test_short_lines_ignored(self) -> None:
        output = "incomplete\n5\t2\tgood.txt\n"
        assert _sum_added_lines(output) == 5


# ---------------------------------------------------------------------------
# TestShortItemIds
# ---------------------------------------------------------------------------


class TestShortItemIds:
    """Tests for _short_item_ids — derive short tracker IDs from ops paths."""

    def test_wi_inv_meta_prefixes(self) -> None:
        files = [
            ".agent/tracker-workspace/.ops/.WI-jafat-jujih-rulon.ops",
            ".agent/tracker/.ops/.INV-luhur-davag-vihut.ops",
            ".agent/tracker/.ops/.META-huvuh-gugir-tuhur.ops",
        ]
        assert _short_item_ids(files) == ["WI-jafat", "INV-luhur", "META-huvuh"]

    def test_first_seen_order_preserved_and_deduped(self) -> None:
        files = [
            ".agent/tracker/.ops/.WI-jafat-aaa.ops",
            ".agent/tracker/.ops/.INV-luhur-bbb.ops",
            ".agent/tracker/.ops/.WI-jafat-aaa.ops",  # duplicate id
        ]
        assert _short_item_ids(files) == ["WI-jafat", "INV-luhur"]

    def test_non_item_files_skipped(self) -> None:
        files = [
            ".agent/tracker/.ops/.gitattributes",
            ".agent/tracker/.ops/.edit-mode",
            ".agent/tracker/.ops/.WI-jafat-aaa.ops",
        ]
        assert _short_item_ids(files) == ["WI-jafat"]

    def test_empty_list(self) -> None:
        assert _short_item_ids([]) == []


# ---------------------------------------------------------------------------
# TestFormatSyncTitle
# ---------------------------------------------------------------------------


class TestFormatSyncTitle:
    """Tests for _format_sync_title — the rich, varied sync-PR title."""

    def test_rich_variant_with_items(self) -> None:
        title = _format_sync_title(6, 142, ["INV-luhur", "INV-virik", "INV-numat"])
        assert title == "tracker: 6 files (142 ops) — INV-luhur, INV-virik, INV-numat"

    def test_singular_file_word(self) -> None:
        title = _format_sync_title(1, 12, ["WI-test"])
        assert title == "tracker: 1 file (12 ops) — WI-test"

    def test_more_than_max_ids_summarized(self) -> None:
        ids = ["WI-a", "INV-b", "WI-c", "META-d", "WI-e"]
        title = _format_sync_title(5, 90, ids)
        assert title == "tracker: 5 files (90 ops) — WI-a, INV-b, WI-c +2 more"

    def test_no_item_ids_falls_back_to_count_only(self) -> None:
        # Defensive: only non-item tracker files changed → no IDs extractable.
        title = _format_sync_title(2, 7, [])
        assert title == "tracker: 2 files (7 ops)"

    def test_huge_batch_does_not_enumerate_all_ids(self) -> None:
        # A 100-item sync must stay a short title: at most max_ids names,
        # then a "+N more" summary — never a 100-ID enumeration.
        ids = [f"WI-i{n:03d}" for n in range(100)]
        title = _format_sync_title(100, 4200, ids)
        assert title == "tracker: 100 files (4200 ops) — WI-i000, WI-i001, WI-i002 +97 more"
        # Title length stays bounded regardless of batch size.
        assert len(title) < 80
        # Only the first max_ids IDs appear verbatim; the rest are summarized.
        assert "WI-i003" not in title
        assert title.count(", ") == 2  # exactly max_ids (3) names listed


# ---------------------------------------------------------------------------
# TestPendingSyncLines
# ---------------------------------------------------------------------------


class TestPendingSyncLines:
    """Tests for pending_sync_lines — counts pending tracker ops lines.

    The function first tries ``rev-parse --verify origin/dev`` to determine
    the diff base.  If origin/dev exists, it diffs against that (preventing
    re-sync of already-merged ops).  If not, it falls back to HEAD.
    All existing tests simulate origin/dev being available (the common case).
    """

    # Helper: rev-parse origin/dev succeeds (common case)
    _REV_PARSE_OK = _make_completed_process(stdout="abc123\n")

    # Helper: rev-parse origin/dev fails (fallback case)
    _REV_PARSE_FAIL = _make_completed_process(returncode=1)

    @patch("hypergumbo_tracker.sync._git")
    def test_with_changes(
        self, mock_git: MagicMock, tmp_path: Path,
    ) -> None:
        mock_git.side_effect = [
            self._REV_PARSE_OK,  # rev-parse origin/dev
            _make_completed_process(
                stdout="10\t2\t.agent/tracker/.ops/.WI-a.ops\n"
            ),  # diff origin/dev --numstat
            _make_completed_process(stdout=""),  # ls-files
        ]
        assert pending_sync_lines(tmp_path) == 10

    @patch("hypergumbo_tracker.sync._git")
    def test_no_changes(
        self, mock_git: MagicMock, tmp_path: Path,
    ) -> None:
        mock_git.side_effect = [
            self._REV_PARSE_OK,  # rev-parse origin/dev
            _make_completed_process(stdout=""),  # diff origin/dev
            _make_completed_process(stdout=""),  # ls-files
        ]
        assert pending_sync_lines(tmp_path) == 0

    @patch("hypergumbo_tracker.sync._git")
    def test_git_failure(
        self, mock_git: MagicMock, tmp_path: Path,
    ) -> None:
        mock_git.side_effect = [
            self._REV_PARSE_OK,  # rev-parse origin/dev
            _make_completed_process(returncode=1),  # diff fails
            _make_completed_process(returncode=1),  # ls-files fails
        ]
        assert pending_sync_lines(tmp_path) == 0

    @patch("hypergumbo_tracker.sync._git")
    def test_untracked_files(
        self, mock_git: MagicMock, tmp_path: Path,
    ) -> None:
        # Create an untracked ops file
        ops_dir = tmp_path / ".agent" / "tracker" / ".ops"
        ops_dir.mkdir(parents=True)
        ops_file = ops_dir / ".WI-new.ops"
        ops_file.write_text("line1\nline2\nline3\n")

        mock_git.side_effect = [
            self._REV_PARSE_OK,  # rev-parse origin/dev
            _make_completed_process(stdout=""),  # diff (no tracked changes)
            _make_completed_process(
                stdout=".agent/tracker/.ops/.WI-new.ops\n"
            ),  # ls-files
        ]
        assert pending_sync_lines(tmp_path) == 3

    @patch("hypergumbo_tracker.sync._git")
    def test_combined_tracked_and_untracked(
        self, mock_git: MagicMock, tmp_path: Path,
    ) -> None:
        # Create an untracked file
        ops_dir = tmp_path / ".agent" / "tracker-workspace" / ".ops"
        ops_dir.mkdir(parents=True)
        (ops_dir / ".WI-u.ops").write_text("a\nb\n")

        mock_git.side_effect = [
            self._REV_PARSE_OK,  # rev-parse origin/dev
            _make_completed_process(
                stdout="5\t0\t.agent/tracker/.ops/.WI-t.ops\n"
            ),  # tracked changes
            _make_completed_process(
                stdout=".agent/tracker-workspace/.ops/.WI-u.ops\n"
            ),  # untracked
        ]
        assert pending_sync_lines(tmp_path) == 7

    @patch("hypergumbo_tracker.sync._git")
    def test_untracked_file_missing(
        self, mock_git: MagicMock, tmp_path: Path,
    ) -> None:
        """ls-files lists a file that doesn't exist on disk (race condition)."""
        mock_git.side_effect = [
            self._REV_PARSE_OK,  # rev-parse origin/dev
            _make_completed_process(stdout=""),
            _make_completed_process(
                stdout=".agent/tracker/.ops/.WI-gone.ops\n"
            ),
        ]
        # File doesn't exist, so is_file() returns False; counted as 0
        assert pending_sync_lines(tmp_path) == 0

    @patch("hypergumbo_tracker.sync._git")
    def test_untracked_file_oserror(
        self, mock_git: MagicMock, tmp_path: Path,
    ) -> None:
        """OSError reading an untracked file is silently skipped."""
        ops_dir = tmp_path / ".agent" / "tracker" / ".ops"
        ops_dir.mkdir(parents=True)
        ops_file = ops_dir / ".WI-err.ops"
        ops_file.write_text("line1\n")

        mock_git.side_effect = [
            self._REV_PARSE_OK,  # rev-parse origin/dev
            _make_completed_process(stdout=""),  # diff
            _make_completed_process(
                stdout=".agent/tracker/.ops/.WI-err.ops\n"
            ),  # ls-files
        ]

        original_read = Path.read_text

        def failing_read(self_path: Path, *a: Any, **kw: Any) -> str:
            if self_path.name == ".WI-err.ops":
                raise OSError("permission denied")
            return original_read(self_path, *a, **kw)

        with patch.object(Path, "read_text", failing_read):
            result = pending_sync_lines(tmp_path)
        assert result == 0

    @patch("hypergumbo_tracker.sync._git")
    def test_diffs_against_origin_dev_not_head(
        self, mock_git: MagicMock, tmp_path: Path,
    ) -> None:
        """pending_sync_lines diffs against origin/dev, not HEAD.

        After do_sync merges ops to origin/dev, the ops are still dirty
        relative to the feature branch HEAD.  Diffing against origin/dev
        correctly shows 0 pending lines, preventing re-sync of already-synced
        ops; diffing against HEAD would keep re-triggering sync on the same
        ops and open duplicate tracker sync PRs.
        """
        mock_git.side_effect = [
            self._REV_PARSE_OK,  # rev-parse origin/dev
            _make_completed_process(stdout=""),  # diff origin/dev (clean)
            _make_completed_process(stdout=""),  # ls-files
        ]
        assert pending_sync_lines(tmp_path) == 0

        # Verify the diff was against origin/dev, not HEAD
        diff_call = mock_git.call_args_list[1]
        assert "origin/dev" in diff_call.args[1:]
        assert "HEAD" not in diff_call.args[1:]

    @patch("hypergumbo_tracker.sync._git")
    def test_falls_back_to_head_when_origin_dev_missing(
        self, mock_git: MagicMock, tmp_path: Path,
    ) -> None:
        """Falls back to HEAD when origin/dev ref doesn't exist.

        In a fresh clone or disconnected state, origin/dev may not exist.
        The function should gracefully fall back to diffing against HEAD.
        """
        mock_git.side_effect = [
            self._REV_PARSE_FAIL,  # rev-parse origin/dev fails
            _make_completed_process(
                stdout="5\t0\t.agent/tracker/.ops/.WI-a.ops\n"
            ),  # diff HEAD --numstat
            _make_completed_process(stdout=""),  # ls-files
        ]
        assert pending_sync_lines(tmp_path) == 5

        # Verify fallback used HEAD
        diff_call = mock_git.call_args_list[1]
        assert "HEAD" in diff_call.args[1:]


#: A config without a ``sync`` section: remote ``origin``, branch ``dev``.
_ORIGIN_DEV = make_test_config()


class TestSyncSetupCheck:
    """Tests for _check_sync_prerequisites — setup wizard check #21."""

    def test_no_repo_root(self, tmp_path: Path) -> None:
        from hypergumbo_tracker.setup import _check_sync_prerequisites

        result = _check_sync_prerequisites(tmp_path, repo_root=None, config=_ORIGIN_DEV)
        assert result.status == "ok"
        assert "skipped" in result.message.lower()

    @patch("hypergumbo_tracker.setup._find_git_dir")
    def test_no_remote(
        self, mock_find_git: MagicMock, tmp_path: Path
    ) -> None:
        from hypergumbo_tracker.setup import _check_sync_prerequisites

        mock_find_git.return_value = tmp_path / ".git"

        with patch("subprocess.run") as mock_run:
            mock_run.return_value = _make_completed_process(returncode=1)
            result = _check_sync_prerequisites(
                tmp_path, repo_root=tmp_path, config=_ORIGIN_DEV
            )

        assert result.status == "warn"
        assert "remote" in result.message.lower()

    @patch("hypergumbo_tracker.setup._find_git_dir")
    def test_no_token(
        self,
        mock_find_git: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from hypergumbo_tracker.setup import _check_sync_prerequisites

        mock_find_git.return_value = tmp_path / ".git"
        monkeypatch.delenv("FORGEJO_TOKEN", raising=False)

        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                _make_completed_process(
                    stdout="https://codeberg.org/o/r.git"
                ),  # remote
                _make_completed_process(stdout="User\n"),  # user.name
                _make_completed_process(stdout="u@e.com\n"),  # user.email
            ]
            result = _check_sync_prerequisites(
                tmp_path, repo_root=tmp_path, config=_ORIGIN_DEV
            )

        assert result.status == "warn"
        assert "FORGEJO_TOKEN" in result.message

    @patch("hypergumbo_tracker.setup._find_git_dir")
    def test_no_git_identity(
        self,
        mock_find_git: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from hypergumbo_tracker.setup import _check_sync_prerequisites

        mock_find_git.return_value = tmp_path / ".git"
        monkeypatch.setenv("FORGEJO_TOKEN", "tok")

        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                _make_completed_process(
                    stdout="https://codeberg.org/o/r.git"
                ),  # remote
                _make_completed_process(stdout=""),  # user.name (empty)
                _make_completed_process(stdout=""),  # user.email (empty)
            ]
            result = _check_sync_prerequisites(
                tmp_path, repo_root=tmp_path, config=_ORIGIN_DEV
            )

        assert result.status == "warn"
        assert "identity" in result.message.lower()

    @patch("hypergumbo_tracker.setup._find_git_dir")
    def test_all_ok(
        self,
        mock_find_git: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from hypergumbo_tracker.setup import _check_sync_prerequisites

        mock_find_git.return_value = tmp_path / ".git"
        monkeypatch.setenv("FORGEJO_TOKEN", "tok")

        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                _make_completed_process(
                    stdout="https://codeberg.org/o/r.git"
                ),  # remote
                _make_completed_process(stdout="User\n"),  # user.name
                _make_completed_process(stdout="u@e.com\n"),  # user.email
            ]
            result = _check_sync_prerequisites(
                tmp_path, repo_root=tmp_path, config=_ORIGIN_DEV
            )

        assert result.status == "ok"

    @patch("hypergumbo_tracker.setup._find_git_dir")
    def test_token_in_env_file(
        self,
        mock_find_git: MagicMock,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Token in .env file (not os.environ) is detected."""
        from hypergumbo_tracker.setup import _check_sync_prerequisites

        mock_find_git.return_value = tmp_path / ".git"
        monkeypatch.delenv("FORGEJO_TOKEN", raising=False)

        # Write a .env file in the repo root
        (tmp_path / ".env").write_text("FORGEJO_TOKEN=tok_from_env\n")

        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                _make_completed_process(
                    stdout="https://codeberg.org/o/r.git"
                ),  # remote
                _make_completed_process(stdout="User\n"),  # user.name
                _make_completed_process(stdout="u@e.com\n"),  # user.email
            ]
            result = _check_sync_prerequisites(
                tmp_path, repo_root=tmp_path, config=_ORIGIN_DEV
            )

        assert result.status == "ok"


class TestSyncSetupCheckForgeToken:
    """Check 22 accepts exactly the token ``htrac sync`` presents to the
    origin's forge (HG_GITHUB_TOKEN for github, FORGEJO_TOKEN for forgejo).
    Looking only for FORGEJO_TOKEN would warn on a correctly configured github
    repository and pass one that has only the Codeberg token, which github.com
    rejects (INV-zulin)."""

    @staticmethod
    def _run(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        origin: str | None,
        env_file: str = "",
        lists: str | None = None,
    ) -> Any:
        """``lists`` is what the remote answers when it is asked for the refs
        of a remote that merges what is pushed to it: asked only of an origin
        whose URL is no forge's."""
        from hypergumbo_tracker.setup import _check_sync_prerequisites

        for name in ("FORGEJO_TOKEN", "HG_GITHUB_TOKEN"):
            monkeypatch.delenv(name, raising=False)
        if env_file:
            (tmp_path / ".env").write_text(env_file)
        remote = (
            _make_completed_process(stdout=origin + "\n")
            if origin is not None
            else _make_completed_process(returncode=2)
        )
        asked = [] if lists is None else [_make_completed_process(stdout=lists)]
        with patch("subprocess.run") as mock_run:
            mock_run.side_effect = [
                remote,
                *asked,
                _make_completed_process(stdout="User\n"),
                _make_completed_process(stdout="u@e.com\n"),
            ]
            return _check_sync_prerequisites(tmp_path, repo_root=tmp_path, config=_ORIGIN_DEV)

    @pytest.mark.parametrize("origin", [
        "https://github.com/o/r.git",
        "git@github.com:o/r.git",
    ])
    def test_github_origin_with_its_token_is_ok(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: str,
    ) -> None:
        result = self._run(
            tmp_path, monkeypatch, origin, "HG_GITHUB_TOKEN=ghp_x\n",
        )
        assert result.status == "ok", result.details

    def test_github_origin_with_only_the_forgejo_token_warns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        result = self._run(
            tmp_path, monkeypatch, "https://github.com/o/r.git",
            "FORGEJO_TOKEN=cb_x\n",
        )
        assert result.status == "warn"
        assert "HG_GITHUB_TOKEN" in result.message
        assert "github" in result.message

    def test_forgejo_origin_with_only_the_github_token_warns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        result = self._run(
            tmp_path, monkeypatch, "https://codeberg.org/o/r.git",
            "HG_GITHUB_TOKEN=ghp_x\n",
        )
        assert result.status == "warn"
        assert "FORGEJO_TOKEN" in result.message

    def test_quoted_env_value_counts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Read with sync's own ``.env`` parser, so a value sync accepts
        (quoted) is accepted here too."""
        result = self._run(
            tmp_path, monkeypatch, "https://github.com/o/r.git",
            'HG_GITHUB_TOKEN="ghp_x"\n',
        )
        assert result.status == "ok", result.details

    def test_unparsable_origin_warns(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        result = self._run(
            tmp_path, monkeypatch, "/srv/git/local-mirror",
            "HG_GITHUB_TOKEN=ghp_x\n", lists="",
        )
        assert result.status == "warn"
        assert "parse" in result.message.lower()

    def test_an_origin_that_merges_what_is_pushed_needs_no_token(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        result = self._run(
            tmp_path, monkeypatch, "/var/repos/shared.git",
            lists="0123456789abcdef0123456789abcdef01234567\trefs/notes/ci\n",
        )
        assert result.status == "ok", result.details

    def test_no_origin_accepts_either_token(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """With no origin the forge is unknown, so either token satisfies the
        token half (sync's own fail-fast rule); only the remote is reported."""
        result = self._run(tmp_path, monkeypatch, None, "HG_GITHUB_TOKEN=ghp_x\n")
        assert result.status == "warn"
        assert not any("TOKEN" in d for d in result.details)

    def test_no_origin_and_no_token_names_both(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        result = self._run(tmp_path, monkeypatch, None)
        assert any(
            "HG_GITHUB_TOKEN" in d and "FORGEJO_TOKEN" in d
            for d in result.details
        )

    @pytest.mark.parametrize("origin,backend", [
        ("https://github.com/o/r.git", "github"),
        ("https://codeberg.org/o/r.git", "forgejo"),
    ])
    @pytest.mark.parametrize("present", ["HG_GITHUB_TOKEN", "FORGEJO_TOKEN"])
    def test_agrees_with_sync_preflight_token_choice(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        origin: str,
        backend: str,
        present: str,
    ) -> None:
        """The setup check and sync read one table, so they cannot disagree."""
        from hypergumbo_tracker.sync import FORGEJO_TOKEN_VARS

        result = self._run(tmp_path, monkeypatch, origin, f"{present}=t\n")
        read = (
            _ORIGIN_DEV.sync_github_token_env if backend == "github"
            else FORGEJO_TOKEN_VARS
        )
        assert (result.status == "ok") == (present in read)


# ---------------------------------------------------------------------------
# Failover detection
# ---------------------------------------------------------------------------


class TestParseLogDate:
    """Tests for _parse_log_date — filename validation and date extraction."""

    def test_valid_filename(self) -> None:
        dt = _parse_log_date("sync-2026-03-15.log")
        assert dt is not None
        assert dt.year == 2026
        assert dt.month == 3
        assert dt.day == 15
        assert dt.tzinfo == timezone.utc

    def test_invalid_date_returns_none(self) -> None:
        """Feb 30 doesn't exist — should return None, not raise."""
        assert _parse_log_date("sync-2026-02-30.log") is None

    def test_wrong_prefix(self) -> None:
        assert _parse_log_date("tracker-2026-03-15.log") is None

    def test_wrong_extension(self) -> None:
        assert _parse_log_date("sync-2026-03-15.txt") is None

    def test_no_date(self) -> None:
        assert _parse_log_date("sync-.log") is None

    def test_partial_date(self) -> None:
        assert _parse_log_date("sync-2026-03.log") is None

    def test_empty_string(self) -> None:
        assert _parse_log_date("") is None

    def test_extra_suffix(self) -> None:
        """Extra characters after .log should not match."""
        assert _parse_log_date("sync-2026-03-15.log.bak") is None


class TestGcOldLogs:
    """Tests for gc_old_logs — safe 30-day log rotation."""

    def test_deletes_old_logs(self, tmp_path: Path) -> None:
        """Files older than RETENTION_DAYS are deleted."""
        now = datetime(2026, 3, 15, tzinfo=timezone.utc)
        old_date = now - timedelta(days=RETENTION_DAYS + 1)
        old_name = f"sync-{old_date.strftime('%Y-%m-%d')}.log"
        (tmp_path / old_name).write_text("old data")

        deleted = gc_old_logs(tmp_path, now=now)
        assert old_name in deleted
        assert not (tmp_path / old_name).exists()

    def test_keeps_recent_logs(self, tmp_path: Path) -> None:
        """Files within RETENTION_DAYS are kept."""
        now = datetime(2026, 3, 15, tzinfo=timezone.utc)
        recent_name = "sync-2026-03-14.log"
        (tmp_path / recent_name).write_text("recent data")

        deleted = gc_old_logs(tmp_path, now=now)
        assert deleted == []
        assert (tmp_path / recent_name).exists()

    def test_keeps_exactly_at_cutoff(self, tmp_path: Path) -> None:
        """Files exactly RETENTION_DAYS old are kept (cutoff is exclusive)."""
        now = datetime(2026, 3, 15, tzinfo=timezone.utc)
        cutoff_date = now - timedelta(days=RETENTION_DAYS)
        cutoff_name = f"sync-{cutoff_date.strftime('%Y-%m-%d')}.log"
        (tmp_path / cutoff_name).write_text("boundary data")

        deleted = gc_old_logs(tmp_path, now=now)
        assert deleted == []
        assert (tmp_path / cutoff_name).exists()

    def test_ignores_non_log_files(self, tmp_path: Path) -> None:
        """Files not matching the pattern are never deleted."""
        now = datetime(2026, 3, 15, tzinfo=timezone.utc)
        # Create a very old non-log file
        (tmp_path / "important-data.txt").write_text("keep me")
        (tmp_path / "sync-not-a-date.log").write_text("weird name")
        # Also create an old log to prove GC runs
        old_date = now - timedelta(days=RETENTION_DAYS + 5)
        old_name = f"sync-{old_date.strftime('%Y-%m-%d')}.log"
        (tmp_path / old_name).write_text("old")

        deleted = gc_old_logs(tmp_path, now=now)
        assert old_name in deleted
        assert (tmp_path / "important-data.txt").exists()
        assert (tmp_path / "sync-not-a-date.log").exists()

    def test_ignores_directories(self, tmp_path: Path) -> None:
        """Subdirectories are never deleted, even if name matches."""
        now = datetime(2026, 3, 15, tzinfo=timezone.utc)
        old_date = now - timedelta(days=RETENTION_DAYS + 1)
        dir_name = f"sync-{old_date.strftime('%Y-%m-%d')}.log"
        (tmp_path / dir_name).mkdir()

        deleted = gc_old_logs(tmp_path, now=now)
        assert deleted == []
        assert (tmp_path / dir_name).is_dir()

    def test_handles_nonexistent_dir(self) -> None:
        """Returns empty list for nonexistent directory."""
        deleted = gc_old_logs(Path("/nonexistent/dir"))
        assert deleted == []

    def test_handles_unlink_permission_error(self, tmp_path: Path) -> None:
        """OSError on unlink is caught and skipped."""
        now = datetime(2026, 3, 15, tzinfo=timezone.utc)
        old_date = now - timedelta(days=RETENTION_DAYS + 1)
        old_name = f"sync-{old_date.strftime('%Y-%m-%d')}.log"
        old_path = tmp_path / old_name
        old_path.write_text("old data")

        with patch.object(Path, "unlink", side_effect=OSError("perm")):
            deleted = gc_old_logs(tmp_path, now=now)

        # unlink failed — file still exists, not in deleted list
        assert deleted == []
        assert old_path.exists()

    def test_deletes_multiple_old_keeps_multiple_recent(
        self, tmp_path: Path,
    ) -> None:
        """Correctly handles a mix of old and recent files."""
        now = datetime(2026, 3, 15, tzinfo=timezone.utc)
        old_names = []
        for days_ago in [35, 40, 60]:
            dt = now - timedelta(days=days_ago)
            name = f"sync-{dt.strftime('%Y-%m-%d')}.log"
            (tmp_path / name).write_text("old")
            old_names.append(name)

        recent_names = []
        for days_ago in [0, 5, 29]:
            dt = now - timedelta(days=days_ago)
            name = f"sync-{dt.strftime('%Y-%m-%d')}.log"
            (tmp_path / name).write_text("recent")
            recent_names.append(name)

        deleted = gc_old_logs(tmp_path, now=now)
        assert sorted(deleted) == sorted(old_names)
        for name in recent_names:
            assert (tmp_path / name).exists()

    def test_returns_sorted_list(self, tmp_path: Path) -> None:
        """Deleted filenames are returned in sorted order."""
        now = datetime(2026, 3, 15, tzinfo=timezone.utc)
        names = []
        for days_ago in [45, 35, 55]:
            dt = now - timedelta(days=days_ago)
            name = f"sync-{dt.strftime('%Y-%m-%d')}.log"
            (tmp_path / name).write_text("old")
            names.append(name)

        deleted = gc_old_logs(tmp_path, now=now)
        assert deleted == sorted(deleted)


class TestInitSyncLog:
    """Tests for init_sync_log — directory creation and log file opening."""

    def test_creates_log_dir(self, tmp_path: Path) -> None:
        log_dir = init_sync_log(tmp_path)
        assert log_dir is not None
        assert log_dir.is_dir()
        assert log_dir == tmp_path / ".agent" / ".sync-logs"

    def test_creates_daily_log_file(self, tmp_path: Path) -> None:
        import time as time_mod

        init_sync_log(tmp_path)
        today = time_mod.strftime("%Y-%m-%d")
        log_file = tmp_path / ".agent" / ".sync-logs" / f"sync-{today}.log"
        # File exists (may be empty since we haven't written yet)
        assert log_file.exists()

    def test_returns_none_on_readonly_filesystem(
        self, tmp_path: Path,
    ) -> None:
        with patch.object(Path, "mkdir", side_effect=OSError("read-only")):
            result = init_sync_log(tmp_path)
        assert result is None

    def test_runs_gc_on_init(self, tmp_path: Path) -> None:
        """Garbage collection runs during initialization."""
        log_dir = tmp_path / ".agent" / ".sync-logs"
        log_dir.mkdir(parents=True)
        # Create a very old log file
        (log_dir / "sync-2020-01-01.log").write_text("ancient")

        init_sync_log(tmp_path)
        assert not (log_dir / "sync-2020-01-01.log").exists()


    def test_reentrant_init_reuses_handle(self, tmp_path: Path) -> None:
        """Calling init_sync_log twice reuses the existing handle."""
        import hypergumbo_tracker.sync_log as sl

        result1 = init_sync_log(tmp_path)
        handle1 = sl._log_file_handle
        result2 = init_sync_log(tmp_path)
        handle2 = sl._log_file_handle
        assert result1 == result2
        assert handle1 is handle2  # Same handle, not reopened

    def test_open_failure_returns_none(self, tmp_path: Path) -> None:
        """If open() fails, init returns None and handle stays None."""
        import hypergumbo_tracker.sync_log as sl

        # Reset module state
        sl._log_file_handle = None
        log_dir = tmp_path / ".agent" / ".sync-logs"
        log_dir.mkdir(parents=True)

        with patch("builtins.open", side_effect=OSError("disk full")):
            result = init_sync_log(tmp_path)
        assert result is None
        assert sl._log_file_handle is None


class TestWriteLog:
    """Tests for write_log — dual output to stderr and file."""

    def test_writes_to_stderr(self, capsys: pytest.CaptureFixture[str]) -> None:
        write_log("test message")
        captured = capsys.readouterr()
        assert "sync: test message" in captured.err

    def test_writes_to_file_when_initialized(
        self, tmp_path: Path,
    ) -> None:
        import time as time_mod

        init_sync_log(tmp_path)
        write_log("hello from test")

        today = time_mod.strftime("%Y-%m-%d")
        log_file = tmp_path / ".agent" / ".sync-logs" / f"sync-{today}.log"
        content = log_file.read_text()
        assert "sync: hello from test" in content
        assert "] sync: hello from test" in content  # has timestamp prefix

    def test_write_oserror_is_caught(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        """OSError during file write doesn't crash; stderr still works."""
        import hypergumbo_tracker.sync_log as sl

        init_sync_log(tmp_path)
        # Sabotage the handle to raise on write
        mock_handle = MagicMock()
        mock_handle.closed = False
        mock_handle.write.side_effect = OSError("disk full")
        sl._log_file_handle = mock_handle

        write_log("should not crash")
        captured = capsys.readouterr()
        assert "sync: should not crash" in captured.err


class TestCloseLogAndGetLogDir:
    """Tests for _close_log and get_log_dir."""

    def test_close_log_closes_handle(self, tmp_path: Path) -> None:
        import hypergumbo_tracker.sync_log as sl

        init_sync_log(tmp_path)
        assert sl._log_file_handle is not None
        assert not sl._log_file_handle.closed

        sl._close_log()
        assert sl._log_file_handle is None

    def test_close_log_handles_oserror(self) -> None:
        """OSError on close doesn't crash."""
        import hypergumbo_tracker.sync_log as sl

        mock_handle = MagicMock()
        mock_handle.close.side_effect = OSError("IO error")
        sl._log_file_handle = mock_handle

        sl._close_log()  # Should not raise
        assert sl._log_file_handle is None

    def test_close_log_noop_when_none(self) -> None:
        import hypergumbo_tracker.sync_log as sl

        sl._log_file_handle = None
        sl._close_log()  # Should not raise
        assert sl._log_file_handle is None

    def test_get_log_dir_returns_path(self, tmp_path: Path) -> None:
        init_sync_log(tmp_path)
        from hypergumbo_tracker.sync_log import get_log_dir

        result = get_log_dir()
        assert result == tmp_path / ".agent" / ".sync-logs"

    def test_get_log_dir_returns_none_before_init(self) -> None:
        import hypergumbo_tracker.sync_log as sl

        sl._log_dir = None
        assert sl.get_log_dir() is None


# ---------------------------------------------------------------------------
# TestDoSync stale-pending retry paths
# ---------------------------------------------------------------------------


class TestDoSyncGateContention:
    """do_sync bails out cleanly when another holder owns the sync gate."""

    @pytest.fixture(autouse=True)
    def _mock_init_sync_log(self) -> Any:
        with patch("hypergumbo_tracker.sync.init_sync_log"):
            yield

    def test_returns_blocked_message_when_gate_held(
        self, tmp_path: Path,
    ) -> None:
        """If a concurrent holder owns the gate, do_sync returns exit=1
        with the friendly diagnostic, never enters the work try block."""
        pre = _make_preflight(tmp_path)
        # Acquire the gate from outside ``do_sync`` to simulate a
        # concurrent holder racing past preflight.
        gate_path = pre.git_dir / "TRACKER_SYNC_PENDING"
        fh = open(gate_path, "a+")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fh.write(f"pid={os.getpid()}\nstarted={int(time.time())}\n")
        fh.flush()
        try:
            result = do_sync(repo_root=tmp_path, preflight=pre)
            assert not result.success
            assert result.exit_code == 1
            assert "tracker sync gate locked" in result.error
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            fh.close()
            if gate_path.exists():
                gate_path.unlink()


class TestDoSyncStalePending:
    """Tests for stale-pending detection and retry in do_sync."""

    @pytest.fixture(autouse=True)
    def _mock_init_sync_log(self) -> Any:
        with patch("hypergumbo_tracker.sync.init_sync_log"):
            yield

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._close_pr")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_stale_pending_retry_then_success(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_close: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """First CI poll returns stale_pending, retry succeeds."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *TestDoSync._plumbing_setup(),  # 9 plumbing calls
            _make_completed_process(),       # initial push (1 attempt)
            # stale_pending retry: close PR, repush
            _make_completed_process(),       # repush
            # success: rebase check + cleanup
            *TestDoSync._rebase_check_no_diverge(),  # 2 calls
            *TestDoSync._cleanup(),                   # 5 calls
        ]
        # First find_open_pr for initial, second for after repush
        mock_find_pr.side_effect = [(42, "sha123"), (43, "sha456")]
        # First poll: stale_pending; second: success
        mock_poll.side_effect = ["stale_pending", "success"]
        mock_close.return_value = True
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)

        assert result.success
        assert result.pr_number == 43
        mock_close.assert_called_once()
        assert mock_poll.call_count == 2

    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._close_pr")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_stale_pending_all_retries_exhausted(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_close: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        tmp_path: Path,
    ) -> None:
        """All retries return stale_pending → exit code 3."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *TestDoSync._plumbing_setup(),  # 9 plumbing calls
            _make_completed_process(),       # initial push
            # retry 1: repush
            _make_completed_process(),
            # retry 2: repush
            _make_completed_process(),
            # stale_pending exit: cleanup
            *TestDoSync._cleanup(),          # 5 calls
        ]
        mock_find_pr.side_effect = [
            (42, "sha1"), (43, "sha2"), (44, "sha3"),
        ]
        # 3 polls: initial + 2 retries, all stale_pending
        mock_poll.return_value = "stale_pending"
        mock_close.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)

        assert not result.success
        assert result.exit_code == 3
        assert "hung" in result.error.lower()
        assert mock_close.call_count == 2  # closed twice during retries
        assert mock_poll.call_count == 3   # initial + 2 retries


# ---------------------------------------------------------------------------
# TestDoSync cleanup failure paths
# ---------------------------------------------------------------------------


class TestDoSyncCleanupFailures:
    """Tests for do_sync cleanup failure modes.

    Verifies that the finally block handles errors gracefully: checkout
    failures, unlink OSErrors, and ff-only merge failures should all be
    logged but not crash the sync.
    """

    @staticmethod
    def _plumbing_setup() -> list[Any]:
        """Return git mock side_effect entries for the plumbing setup."""
        return [
            _make_completed_process(),                       # fetch
            _make_completed_process(stdout="abc123\n"),       # rev-parse
            _make_completed_process(),                       # read-tree
            _make_completed_process(),                       # add
            _make_completed_process(stdout="tree456\n"),      # write-tree
            _make_completed_process(
                stdout="12\t0\t.agent/tracker/.ops/.WI-test.ops\n"
            ),  # diff --numstat (op count for title)
            _make_completed_process(stdout="Test User\n"),    # config user.name
            _make_completed_process(stdout="t@e.com\n"),      # config user.email
            _make_completed_process(stdout="commit789\n"),    # commit-tree
            _make_completed_process(),                       # update-ref
        ]

    @staticmethod
    def _rebase_check_no_diverge() -> list[Any]:
        return [
            _make_completed_process(),                       # fetch
            _make_completed_process(stdout="abc123\n"),       # rev-parse
        ]

    @patch("hypergumbo_tracker.sync.init_sync_log")
    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_checkout_failure_logs_and_continues(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        mock_init_log: MagicMock,
        tmp_path: Path,
    ) -> None:
        """If checkout HEAD fails during cleanup, it's logged but sync
        still reports success (PR was already merged on remote)."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            # Cleanup:
            _make_completed_process(),  # fetch
            _make_completed_process(
                returncode=1, stderr="error: pathspec"
            ),  # checkout HEAD -- FAILS
            _make_completed_process(stdout=""),  # ls-files --others
            _make_completed_process(),  # merge --ff-only
            _make_completed_process(),  # branch -D
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success
        assert result.pr_number == 42

    @patch("hypergumbo_tracker.sync.init_sync_log")
    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_unlink_oserror_logs_and_continues(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        mock_init_log: MagicMock,
        tmp_path: Path,
    ) -> None:
        """If unlink raises OSError, cleanup logs the error and
        continues to the ff-only merge."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        ops_file = ".agent/tracker/.ops/.WI-test.ops"
        pre = _make_preflight(tmp_path, changed_files=[ops_file])

        # Create the ops file so unlink is attempted
        ops_path = tmp_path / ops_file
        ops_path.parent.mkdir(parents=True, exist_ok=True)
        ops_path.write_text("ops data\n")

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            # Cleanup:
            _make_completed_process(),  # fetch
            _make_completed_process(),  # checkout HEAD
            _make_completed_process(stdout=f"{ops_file}\n"),  # ls-files
            _make_completed_process(),  # merge --ff-only
            _make_completed_process(),  # branch -D
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        # Patch unlink to raise OSError
        original_unlink = Path.unlink

        def mock_unlink(self_path: Path, *a: Any, **kw: Any) -> None:
            if ".WI-test.ops" in str(self_path):
                raise OSError("permission denied")
            original_unlink(self_path, *a, **kw)

        with patch.object(Path, "unlink", mock_unlink):
            result = do_sync(repo_root=tmp_path, preflight=pre)

        # Sync still succeeds (PR merged on remote)
        assert result.success

        # File still exists (unlink was blocked)
        assert ops_path.exists()

    @patch("hypergumbo_tracker.sync.init_sync_log")
    @patch("hypergumbo_tracker.sync.time")
    @patch("hypergumbo_tracker.sync._merge_pr")
    @patch("hypergumbo_tracker.sync._poll_ci")
    @patch("hypergumbo_tracker.sync._find_open_pr")
    @patch("hypergumbo_tracker.sync._git")
    def test_ff_merge_failure_logs_and_continues(
        self,
        mock_git: MagicMock,
        mock_find_pr: MagicMock,
        mock_poll: MagicMock,
        mock_merge: MagicMock,
        mock_time: MagicMock,
        mock_init_log: MagicMock,
        tmp_path: Path,
    ) -> None:
        """If ff-only merge fails during cleanup, sync still reports
        success — the PR was already merged on origin/dev."""
        mock_time.strftime.return_value = "20260218-120000"
        mock_time.sleep = MagicMock()
        pre = _make_preflight(tmp_path)

        mock_git.side_effect = [
            *self._plumbing_setup(),
            _make_completed_process(),  # push
            *self._rebase_check_no_diverge(),
            # Cleanup:
            _make_completed_process(),  # fetch
            _make_completed_process(),  # checkout HEAD
            _make_completed_process(stdout=""),  # ls-files --others
            _make_completed_process(
                returncode=1,
                stderr="fatal: Not possible to fast-forward",
            ),  # merge --ff-only FAILS
            _make_completed_process(),  # branch -D
        ]
        mock_find_pr.return_value = (42, "sha123")
        mock_poll.return_value = "success"
        mock_merge.return_value = True

        result = do_sync(repo_root=tmp_path, preflight=pre)
        assert result.success
        assert result.pr_number == 42
