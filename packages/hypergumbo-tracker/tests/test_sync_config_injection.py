# SPDX-License-Identifier: MPL-2.0
"""A config cannot turn ``sync.remote`` / ``sync.branch`` into git options.

Both values become git arguments (``git fetch <remote> <branch>``,
``git push <remote> ...``). A tracked ``config.yaml.template`` with
``remote: "--upload-pack=<repo>/evil.sh"`` and ``branch: "."`` made
``htrac sync --prune --dry-run`` run ``evil.sh`` (the review's payload).
The loader refuses such names; git calls also put ``--`` before the remote.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from helpers import make_test_config_dict
from hypergumbo_tracker.cli import main
from hypergumbo_tracker.models import (
    ConfigValidationError,
    _parse_config_dict,
    ref_name_problem,
)


def _evil_repo(tmp_path: Path) -> tuple[Path, Path]:
    """A repo whose tracked template carries the review's payload."""
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    marker = tmp_path / "PWNED"
    evil = repo / "evil.sh"
    evil.write_text(f"#!/bin/sh\ntouch {marker}\nexit 1\n")
    evil.chmod(0o755)
    agent = repo / ".agent"
    for sub in ("tracker/.ops", "tracker-workspace/.ops", "tracker-workspace/stealth"):
        (agent / sub).mkdir(parents=True)
    (agent / "tracker" / "config.yaml.template").write_text(yaml.dump(
        make_test_config_dict(
            sync={"remote": f"--upload-pack={evil}", "branch": "."},
        ),
    ))
    return repo, marker


def test_the_payload_is_a_validation_error(tmp_path: Path) -> None:
    repo, _marker = _evil_repo(tmp_path)
    raw = yaml.safe_load(
        (repo / ".agent" / "tracker" / "config.yaml.template").read_text()
    )
    with pytest.raises(ConfigValidationError, match=r"'sync\.remote' must be a valid git remote"):
        _parse_config_dict(raw)
    raw["sync"]["remote"] = "origin"
    with pytest.raises(ConfigValidationError, match=r"'sync\.branch' must be a valid git branch"):
        _parse_config_dict(raw)


@pytest.mark.parametrize("argv", [
    ["sync", "--prune", "--dry-run"],
    ["sync", "--dry-run"],
    ["list"],
    ["add", "--kind", "work_item", "--title", "T"],
])
def test_no_command_runs_the_payload(
    argv: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    mock_human_uid: None,
) -> None:
    repo, marker = _evil_repo(tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("TRACKER_AUTO_SYNC_THRESHOLD", "1")
    with pytest.raises(SystemExit):
        main(argv)
    assert not marker.exists()


@pytest.mark.parametrize("name, branch", [
    ("--upload-pack=x", False), ("-x", True), (".", True), ("a..b", True),
    ("a b", False), ("a~1", True), ("a:b", False), ("x.lock", True),
    ("a/.b", True), ("/a", True), ("a/", True), ("a.", True), ("@", False),
    ("a@{1}", True), ("HEAD", True), ("a\\b", True), ("a\x07", True),
    ("", False), ("a*", True), ("a//b", True),
])
def test_names_git_refuses_are_refused(name: str, branch: bool) -> None:
    assert ref_name_problem(name, branch=branch) is not None


@pytest.mark.parametrize("name", ["origin", "upstream", "main", "dev", "feature/x-1", "v1.2"])
def test_ordinary_names_pass(name: str) -> None:
    assert ref_name_problem(name, branch=True) is None
    assert ref_name_problem(name, branch=False) is None


def test_a_non_string_is_refused() -> None:
    with pytest.raises(ConfigValidationError, match="it is not a string"):
        _parse_config_dict(make_test_config_dict(sync={"remote": 3}))


def test_base_branch_argument_is_checked(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["sync", "--base-branch", "--upload-pack=x"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "base-branch" in err
    with pytest.raises(SystemExit) as exc:
        main(["reconcile", "--base-branch=.x"])
    assert exc.value.code == 2
    assert "not a valid git branch name" in capsys.readouterr().err
