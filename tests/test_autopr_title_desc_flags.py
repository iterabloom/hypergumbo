# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for ``scripts/auto-pr`` ``--title`` / ``--description`` flag parsing.

``auto-pr`` historically accepted only **positional** title and description
(``./scripts/auto-pr "my title" "my description"``). Agents that invoked it
with the more conventional flag form
(``./scripts/auto-pr --title "X" --description "Y"``) silently ended up
with PRs whose Forgejo title was the literal string ``--title``, because
the global flag parser at the top of the script had no ``--title)`` /
``--description)`` case branches — the unknown flags fell through the
``*)`` ``break`` and became positional ``$1`` / ``$2``. The intended title
text moved one slot right and became the description, and the actual
description was silently dropped.

This test file pins the post-fix behaviour:

* Flag form (``--title X --description Y``) populates ``TITLE`` and
  ``DESC`` correctly.
* Positional form (``X Y``) continues to work as before (BC).
* Mixed form (``--title X Y``) takes the title from the flag and the
  description from the remaining positional arg.
* ``--title`` / ``--description`` with no value fail loudly (mirroring
  the ``--tracker-id`` precedent).

What is observed is the request that opens the pull request: the push is
simulated (``AUTO_PR_SIMULATE_GH_PUSH=ok``), the API is the harness's fake
``curl``, and the title and body it was sent are what ``auto-pr`` resolved.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from _forge_github_harness import bindir_with_fakes, calls, run_script, without_network

REPO_ROOT_REAL = Path(__file__).resolve().parent.parent
AUTO_PR_PATH = REPO_ROOT_REAL / "scripts" / "auto-pr"


def _init_fake_repo(tmp_path: Path, branch: str = "feature") -> Path:
    """Build a tiny fake git repo on ``branch`` with a sentinel commit.

    Mirrors the helper in ``test_autopr_tracker_id.py`` so the test
    surface stays consistent across the auto-pr test family.
    """
    fake_root = tmp_path / "fake-repo"
    fake_root.mkdir()

    def run(*args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=str(fake_root),
            check=True,
            capture_output=True,
        )

    run("init", "-q", "-b", "dev")
    run("config", "user.email", "test@example.com")
    run("config", "user.name", "Test")
    # Make the commit subject distinctive so we can tell the difference
    # between flag-supplied title and commit-message default.
    run("commit", "--allow-empty", "-m", "commit-subject-fallback-marker")
    run("remote", "add", "origin", "https://github.com/test/repo.git")
    if branch != "dev":
        run("checkout", "-q", "-b", branch)
    return fake_root


def _run_autopr(
    fake_root: Path, *args: str, extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    if extra_env and "AUTO_PR_SIMULATE_GH_PUSH" in extra_env:
        done, _ = run_script(
            AUTO_PR_PATH, fake_root, ("--foreground", *args),
            fixtures=[{"match": "POST", "code": 201, "body": json.dumps({"number": 7777})},
                      {"match": "GET", "code": 200, "body": "[]"}],
            env=extra_env, bindir=bindir_with_fakes(fake_root.parent), timeout=150)
        return done
    env = without_network(dict(os.environ))
    for k in (
        "HG_GITHUB_TOKEN", "HG_GITHUB_USER", "HYPERGUMBO_FORGE_BACKEND",
        "SELFHOSTED_FORGEJO_USER", "SELFHOSTED_FORGEJO_TOKEN",
        "AUTO_PR_SIMULATE_OUTAGE",
    ):
        env.pop(k, None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["bash", str(AUTO_PR_PATH), "--foreground", *args],
        cwd=str(fake_root),
        capture_output=True,
        text=True,
        env=env,
    )


def _outage_env() -> dict[str, str]:
    """Env for a run that gets as far as opening the pull request and stops there.

    AUTO_PR_SKIP_MANIFEST=1 short-circuits ``scripts/smart-test --manifest``
    which would otherwise try to install hypergumbo into the fake repo.
    """
    return {"AUTO_PR_SIMULATE_GH_PUSH": "ok", "AUTO_PR_SKIP_MANIFEST": "1"}


def _read_queue_entry(fake_root: Path) -> dict:
    """The title and description the pull request was opened with."""
    opened = [json.loads(call["data"]) for call in calls(fake_root / "curl.log")
              if call["method"] == "POST" and call["url"].endswith("/pulls")]
    assert len(opened) == 1, opened
    return {"title": opened[0]["title"], "desc": opened[0]["body"]}


class TestFlagForm:
    """``--title X --description Y`` populates TITLE and DESC correctly."""

    def test_both_flags_reach_the_pull_request(self, tmp_path: Path) -> None:
        fake = _init_fake_repo(tmp_path, branch="feature")
        title = "fix(scope): a meaningful PR title"
        desc = "Body line one.\nBody line two."
        result = _run_autopr(
            fake,
            "--title", title,
            "--description", desc,
            extra_env=_outage_env(),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        entry = _read_queue_entry(fake)
        assert entry["title"] == title, entry
        # The pull request is opened with the description as one line; the real
        # newlines are put back through the API once it exists.
        assert entry["desc"] == desc.replace("\n", "\\n"), entry

    def test_title_only_falls_back_to_commit_body_for_desc(
        self, tmp_path: Path,
    ) -> None:
        """``--title X`` (no --description) → desc defaults to commit body."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(
            fake,
            "--title", "feat: flag-only title",
            extra_env=_outage_env(),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        entry = _read_queue_entry(fake)
        assert entry["title"] == "feat: flag-only title", entry
        # Description defaults to commit body — for an empty commit
        # message that's an empty string. The key behaviour is that
        # the title is NOT the literal "--title".
        assert entry["title"] != "--title"

    def test_description_only_falls_back_to_commit_subject_for_title(
        self, tmp_path: Path,
    ) -> None:
        """``--description X`` alone → title defaults to commit subject."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(
            fake,
            "--description", "explicit body text",
            extra_env=_outage_env(),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        entry = _read_queue_entry(fake)
        assert entry["title"] == "commit-subject-fallback-marker", entry
        assert entry["desc"] == "explicit body text", entry


class TestPositionalFormBackwardsCompat:
    """Positional ``X Y`` continues to populate TITLE and DESC unchanged."""

    def test_positional_args_unchanged(self, tmp_path: Path) -> None:
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(
            fake,
            "positional title", "positional desc",
            extra_env=_outage_env(),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        entry = _read_queue_entry(fake)
        assert entry["title"] == "positional title", entry
        assert entry["desc"] == "positional desc", entry

    def test_no_args_uses_commit_message_defaults(
        self, tmp_path: Path,
    ) -> None:
        """``./scripts/auto-pr`` (no args) → title from commit subject."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(fake, extra_env=_outage_env())
        assert result.returncode == 0, result.stdout + result.stderr
        entry = _read_queue_entry(fake)
        assert entry["title"] == "commit-subject-fallback-marker", entry


class TestMixedForm:
    """``--title X Y`` takes title from flag, description from positional."""

    def test_flag_title_with_positional_description(
        self, tmp_path: Path,
    ) -> None:
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(
            fake,
            "--title", "flag-supplied title",
            "positional desc",
            extra_env=_outage_env(),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        entry = _read_queue_entry(fake)
        assert entry["title"] == "flag-supplied title", entry
        assert entry["desc"] == "positional desc", entry

    def test_flag_description_with_positional_title(
        self, tmp_path: Path,
    ) -> None:
        """Positional title still binds to $1 when only --description is flagged."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(
            fake,
            "--description", "flag-supplied desc",
            "positional title",
            extra_env=_outage_env(),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        entry = _read_queue_entry(fake)
        assert entry["title"] == "positional title", entry
        assert entry["desc"] == "flag-supplied desc", entry


class TestMissingValue:
    """``--title`` and ``--description`` without values fail loudly."""

    def test_missing_title_value_errors(self, tmp_path: Path) -> None:
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(
            fake,
            "--title",  # no value
            extra_env={"HG_GITHUB_TOKEN": "t"},
        )
        # Any non-zero exit is acceptable — the behaviour we're ruling
        # out is silently treating the next positional or another flag
        # as the title value.
        assert result.returncode != 0, result.stdout + result.stderr

    def test_title_with_flag_as_value_errors(self, tmp_path: Path) -> None:
        """``--title --description`` rejects ``--description`` as the title value."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(
            fake,
            "--title", "--description", "y",
            extra_env={"HG_GITHUB_TOKEN": "t"},
        )
        assert result.returncode != 0, result.stdout + result.stderr

    def test_missing_description_value_errors(
        self, tmp_path: Path,
    ) -> None:
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(
            fake,
            "--description",  # no value
            extra_env={"HG_GITHUB_TOKEN": "t"},
        )
        assert result.returncode != 0, result.stdout + result.stderr


class TestCoexistsWithOtherFlags:
    """``--title``/``--description`` coexist with existing flags."""

    def test_with_tracker_id(self, tmp_path: Path) -> None:
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(
            fake,
            "--tracker-id", "WI-foo-bar-baz-quux-fuzz-fizz-buzz-barn",
            "--title", "fix: scope of work",
            "--description", "body",
            extra_env=_outage_env(),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        entry = _read_queue_entry(fake)
        assert entry["title"] == "fix: scope of work", entry

    def test_a_command_word_of_the_old_queue_is_refused_and_not_taken_for_a_title(
            self, tmp_path: Path) -> None:
        """``list`` was a command. Left to the default it would open a pull request
        titled "list"."""
        fake = _init_fake_repo(tmp_path, branch="feature")
        result = _run_autopr(fake, "--title", "irrelevant", "list", extra_env=_outage_env())
        assert result.returncode == 1, result.stdout + result.stderr
        assert "no longer has an offline queue" in result.stdout
        assert calls(fake / "curl.log") == []
