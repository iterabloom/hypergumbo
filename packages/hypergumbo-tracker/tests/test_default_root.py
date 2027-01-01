# SPDX-License-Identifier: MPL-2.0
"""``htrac`` outside any checkout (``default_root.py`` and its use in cli.py).

The settings file is the per-test one of ``conftest._isolate_user_state_home``.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml
from helpers import make_test_config

from hypergumbo_tracker import cli, default_root
from hypergumbo_tracker.cli import EXIT_SUCCESS, EXIT_USER_ERROR, main
from hypergumbo_tracker.models import Tier
from hypergumbo_tracker.signing import user_settings_path
from hypergumbo_tracker.trackerset import TrackerSet


@pytest.fixture(autouse=True)
def _notice_not_yet_said() -> None:
    cli._say_when_behind.cache_clear()


def _tracker(repo: Path, title: str) -> Path:
    root = repo / ".agent"
    for part in ("tracker/.ops", "tracker-workspace/.ops", "tracker-workspace/stealth"):
        (root / part).mkdir(parents=True)
    TrackerSet(root, config=make_test_config()).add(
        kind="work_item", title=title, tier=Tier.WORKSPACE)
    return root


@pytest.fixture
def away(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A directory with no tracker here or above."""
    here = tmp_path / "home"
    here.mkdir()
    monkeypatch.chdir(here)
    return here


def _run(*argv: str) -> int:
    with pytest.raises(SystemExit) as stop:
        main(list(argv))
    return int(stop.value.code or 0)


def _settings(text: str) -> None:
    path = user_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_the_saved_tracker_is_read_outside_any_checkout(
    tmp_path: Path, away: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    root = _tracker(tmp_path / "checkout", "in the checkout")
    assert _run("list") == EXIT_USER_ERROR
    assert "run 'htrac setup' there once" in capsys.readouterr().err
    default_root.save(root)
    assert _run("list") == EXIT_SUCCESS
    assert "in the checkout" in capsys.readouterr().out


def test_a_tracker_here_or_named_comes_before_the_saved_one(
    tmp_path: Path, away: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    default_root.save(_tracker(tmp_path / "saved", "the saved one"))
    named = _tracker(tmp_path / "named", "the named one")
    assert _run("--tracker-root", str(named), "list") == EXIT_SUCCESS
    assert "the named one" in capsys.readouterr().out
    _tracker(away, "the one here")
    assert _run("list") == EXIT_SUCCESS
    out = capsys.readouterr().out
    assert "the one here" in out and "the saved one" not in out


def test_sync_from_outside_looks_at_the_saved_checkout(
    tmp_path: Path, away: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    root = _tracker(tmp_path / "checkout", "x")
    subprocess.run(["git", "init", "-q", str(root.parent)], check=True)  # noqa: S607
    default_root.save(root)
    with patch("hypergumbo_tracker.sync.preflight_check") as preflight:
        preflight.return_value = MagicMock(ok=True, changed_files=[])
        assert _run("sync") == EXIT_SUCCESS
    assert preflight.call_args.args == (root.parent,)


def test_commands_that_make_a_tracker_ignore_the_saved_one(
    tmp_path: Path, away: Path,
) -> None:
    saved = _tracker(tmp_path / "checkout", "x")
    default_root.save(saved)
    with patch("hypergumbo_tracker.cli._cmd_init", return_value=0) as init:
        _run("init")
    assert init.call_args.args[0].tracker_root is None


@pytest.mark.parametrize(("text", "says"), [
    ("default_root: relative/.agent", "must be the full path"),
    ("default_root: 3", "must be the full path"),
    ("default_root: /not/there/.agent", "is not there or may not be read"),
    ("default_root: [", "cannot be read"),
])
def test_a_setting_that_cannot_be_used_is_an_error_that_names_the_file(
    away: Path, capsys: pytest.CaptureFixture[str], text: str, says: str,
) -> None:
    _settings(text)
    assert _run("list") == EXIT_USER_ERROR
    err = capsys.readouterr().err
    assert says in err and str(user_settings_path()) in err


def test_saving_keeps_the_other_settings(tmp_path: Path) -> None:
    _settings("signing:\n  key: /k\n")
    default_root.save(tmp_path)
    assert yaml.safe_load(user_settings_path().read_text()) == {
        "signing": {"key": "/k"}, "default_root": str(tmp_path)}


def _offer(root: Path, answer: object) -> MagicMock:
    with patch("builtins.input", side_effect=[answer]) as asked:
        cli._offer_default_root(root)
    return asked


def test_setup_offers_once_and_says_what_it_would_replace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    _offer(one, "n")
    _offer(one, EOFError())
    assert default_root.saved() is None
    _offer(one, "")
    assert default_root.saved() == one
    assert "Saved in" in capsys.readouterr().out
    assert not _offer(one, "y").called
    assert str(one) in _offer(two, "y").call_args.args[0]
    assert default_root.saved() == two


def test_setup_says_when_the_settings_cannot_be_used(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    _settings("default_root: [")
    _offer(tmp_path, "y")
    err = capsys.readouterr().err
    assert "note: " in err and "error: not saved" in err


@pytest.mark.parametrize(("actor", "offered"), [("human", True), ("agent", False)])
def test_only_a_person_at_a_terminal_is_offered_it(
    tmp_path: Path, actor: str, offered: bool,
) -> None:
    terminal = MagicMock()
    terminal.isatty.return_value = True
    with (
        patch("hypergumbo_tracker.cli.resolve_actor", return_value=(actor, "x")),
        patch("hypergumbo_tracker.cli._offer_default_root") as offer,
        patch.object(sys, "stdin", terminal),
        patch("builtins.input", return_value="y"),
    ):
        _run("setup", "--root", str(tmp_path / ".agent"))
    assert offer.called == offered


def test_setup_in_the_checkout_then_htrac_from_home(
    tmp_path: Path, away: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = _tracker(tmp_path / "checkout", "in the checkout")
    terminal = MagicMock()
    terminal.isatty.return_value = True
    monkeypatch.chdir(root.parent)
    with (
        patch("hypergumbo_tracker.cli.resolve_actor", return_value=("human", "x")),
        patch.object(sys, "stdin", terminal),
        patch("builtins.input", return_value="y"),
    ):
        _run("setup")
    monkeypatch.chdir(away)
    capsys.readouterr()
    assert _run("list") == EXIT_SUCCESS
    assert "in the checkout" in capsys.readouterr().out


def test_a_copy_older_than_the_checkouts_tracker_says_so_once(
    tmp_path: Path, away: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    root = _tracker(tmp_path / "checkout", "x")
    project = root.parent / "packages" / "hypergumbo-tracker"
    project.mkdir(parents=True)
    default_root.save(root)
    for stated, said in (("999.0.0", 1), ("0.0.1", 0)):
        (project / "pyproject.toml").write_text(f'[project]\nversion = "{stated}"\n')
        cli._say_when_behind.cache_clear()
        assert _run("list") == _run("list") == EXIT_SUCCESS
        assert capsys.readouterr().err.count("upgrade your copy") == said
    (project / "pyproject.toml").write_text("[project]\n")
    assert default_root.behind(root) is None
