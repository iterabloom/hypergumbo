# SPDX-License-Identifier: MPL-2.0
"""Where a user's files outside the repository live (``user_state``).

The journal, the guidance directory, the reflection state and ``work_items.md``
follow the config's ``paths`` section: the built-in defaults put them under
``$XDG_STATE_HOME/hypergumbo-tracker``, a config without the key keeps the
original ``~/hypergumbo_lab_notebook`` paths (hypergumbo's own config is such a
config, so its journal and guidance do not move).

The end-to-end test runs the commands of a fresh repository with ``HOME`` and
``XDG_STATE_HOME`` in ``tmp_path`` and a planted ``~/hypergumbo_lab_notebook``
(another repository's stale reflection state, a journal entry under this
clone's id): nothing may be written there, and the only thing read is this
clone's journal entry, by ``recover`` (ops journalled before an upgrade moved
the journal are restored from the original root).
"""
from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from helpers import make_test_config, make_test_config_dict
from hypergumbo_tracker import journal, user_state
from hypergumbo_tracker.cli import _cmd_migrate, main
from hypergumbo_tracker.models import (
    _DEFAULT_CONFIG_RAW,
    ConfigValidationError,
    _parse_config_dict,
    load_config,
)
from hypergumbo_tracker.setup import _check_reflection_state, run_setup
from hypergumbo_tracker.stop_hook import generate_guidance
from hypergumbo_tracker.store import Store

_REPO_ROOT = Path(__file__).resolve().parents[3]
_XDG = make_test_config(state_dir="xdg")


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """HOME and XDG_STATE_HOME in tmp_path; no journal env override."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(journal.JOURNAL_ROOT_ENV, raising=False)
    return home


def _git_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)  # noqa: S607
    return path


def _state(tmp_path: Path) -> Path:
    return tmp_path / "state" / "hypergumbo-tracker"


# ---------------------------------------------------------------------------
# The resolver
# ---------------------------------------------------------------------------


class TestResolver:
    def test_xdg_state_home(self, home: Path, tmp_path: Path) -> None:
        assert user_state.xdg_state_home() == tmp_path / "state"
        assert user_state.xdg_state_home({}) == home / ".local" / "state"
        assert user_state.xdg_state_home({"XDG_STATE_HOME": ""}) == (
            home / ".local" / "state"
        )
        # The specification: a relative value is invalid and ignored.
        assert user_state.xdg_state_home({"XDG_STATE_HOME": "rel/state"}) == (
            home / ".local" / "state"
        )

    def test_state_base(self, home: Path, tmp_path: Path) -> None:
        assert user_state.state_base(None) is None
        assert user_state.state_base("xdg") == _state(tmp_path)
        assert user_state.state_base("~/mine") == home / "mine"
        assert user_state.state_base("/abs/dir") == Path("/abs/dir")

    def test_journal_root_per_layout(self, home: Path, tmp_path: Path) -> None:
        assert journal.journal_root() == (
            home / "hypergumbo_lab_notebook" / "tracker-ops-journal"
        )
        assert journal.journal_root("xdg") == _state(tmp_path) / "journal"
        assert journal.journal_root("~/mine") == home / "mine" / "journal"

    def test_env_override_wins_over_the_config(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv(journal.JOURNAL_ROOT_ENV, str(tmp_path / "env"))
        assert journal.journal_root("xdg") == tmp_path / "env"
        assert journal.journal_root(None) == tmp_path / "env"

    def test_guidance_dir_per_layout(self, home: Path, tmp_path: Path) -> None:
        repo = _git_repo(tmp_path / "repo")
        rid = journal._repo_id(repo.resolve())
        assert user_state.guidance_dir(None, None, repo) == (
            home / "hypergumbo_lab_notebook" / "guidance_log"
        )
        assert user_state.guidance_dir("xdg", None, repo) == (
            _state(tmp_path) / rid / "guidance"
        )
        assert user_state.guidance_dir("xdg", "~/g", repo) == home / "g"
        assert user_state.guidance_dir(None, "/g", repo) == Path("/g")

    def test_two_clones_get_two_guidance_dirs(self, home: Path, tmp_path: Path) -> None:
        a = _git_repo(tmp_path / "a")
        b = _git_repo(tmp_path / "b")
        assert user_state.guidance_dir("xdg", None, a) != (
            user_state.guidance_dir("xdg", None, b)
        )

    def test_clone_toplevel(self, tmp_path: Path) -> None:
        repo = _git_repo(tmp_path / "repo")
        (repo / ".agent").mkdir()
        assert user_state.clone_toplevel(repo / ".agent") == repo.resolve()
        outside = tmp_path / "outside"
        outside.mkdir()
        assert user_state.clone_toplevel(outside) == outside.resolve()


# ---------------------------------------------------------------------------
# The config keys
# ---------------------------------------------------------------------------


class TestPathsKeys:
    def test_absent_keys_keep_the_original_layout(self) -> None:
        cfg = _parse_config_dict(make_test_config_dict())
        assert cfg.state_dir is None
        assert cfg.guidance_dir is None

    def test_built_in_defaults_use_the_state_directory(self) -> None:
        cfg = _parse_config_dict(_DEFAULT_CONFIG_RAW)
        assert cfg.state_dir == "xdg"
        assert cfg.guidance_dir is None

    def test_no_config_file_uses_the_state_directory(self, tmp_path: Path) -> None:
        assert load_config(tmp_path).state_dir == "xdg"

    @pytest.mark.parametrize("state_dir", ["xdg", "~/state", "/abs/state"])
    def test_valid_state_dir(self, state_dir: str) -> None:
        raw = make_test_config_dict(paths={"state_dir": state_dir, "guidance_dir": "~/g"})
        cfg = _parse_config_dict(raw)
        assert cfg.state_dir == state_dir
        assert cfg.guidance_dir == "~/g"

    @pytest.mark.parametrize(
        "paths",
        [
            {"state_dir": "relative/dir"},
            {"state_dir": ""},
            {"state_dir": 5},
            {"guidance_dir": "xdg"},
            {"guidance_dir": "relative"},
            {"state_dir": "~nosuchuser-htrac/x"},
            {"guidance_dir": "~nosuchuser-htrac/x"},
            "xdg",
        ],
    )
    def test_invalid_values_are_refused(self, paths: object) -> None:
        with pytest.raises(ConfigValidationError, match="paths"):
            _parse_config_dict(make_test_config_dict(paths=paths))

    def test_hypergumbo_config_keeps_its_paths(self, home: Path) -> None:
        """Hypergumbo's own config has no ``paths``: journal and guidance stay put.

        Reads the monorepo's tracked template (the host's /etc copy was checked
        by hand to hold no ``paths`` key either).
        """
        template = _REPO_ROOT / ".agent" / "tracker" / "config.yaml.template"
        cfg = _parse_config_dict(yaml.safe_load(template.read_text()))
        assert cfg.state_dir is None
        assert journal.journal_root(cfg.state_dir) == (
            home / "hypergumbo_lab_notebook" / "tracker-ops-journal"
        )
        assert user_state.guidance_dir(cfg.state_dir, cfg.guidance_dir, _REPO_ROOT) == (
            home / "hypergumbo_lab_notebook" / "guidance_log"
        )


# ---------------------------------------------------------------------------
# Each consumer follows the config
# ---------------------------------------------------------------------------


def _store_in(repo: Path, config: object) -> Store:
    ops = repo / ".agent" / "tracker-workspace" / ".ops"
    ops.mkdir(parents=True)
    return Store(ops, config=config)  # type: ignore[arg-type]


class TestConsumers:
    def test_store_mirrors_to_the_state_directory(
        self, home: Path, tmp_path: Path, mock_agent_uid: None,
    ) -> None:
        repo = _git_repo(tmp_path / "repo")
        item_id = _store_in(repo, _XDG).add(kind="work_item", title="T")
        mirrored = (
            _state(tmp_path) / "journal" / journal._repo_id(repo.resolve())
            / ".agent" / "tracker-workspace" / ".ops" / f".{item_id}.ops"
        )
        assert mirrored.is_file()
        assert not (home / "hypergumbo_lab_notebook").exists()

    def test_store_without_the_key_mirrors_to_the_original_root(
        self, home: Path, tmp_path: Path, mock_agent_uid: None,
    ) -> None:
        repo = _git_repo(tmp_path / "repo")
        item_id = _store_in(repo, make_test_config()).add(kind="work_item", title="T")
        mirrored = (
            home / "hypergumbo_lab_notebook" / "tracker-ops-journal"
            / journal._repo_id(repo.resolve())
            / ".agent" / "tracker-workspace" / ".ops" / f".{item_id}.ops"
        )
        assert mirrored.is_file()

    def test_guidance_goes_to_the_clone_guidance_dir(
        self, home: Path, tmp_path: Path,
    ) -> None:
        repo = _git_repo(tmp_path / "repo")
        _store_in(repo, _XDG)
        (repo / ".agent" / "tracker" / ".ops").mkdir(parents=True)
        path = Path(generate_guidance(repo / ".agent", config=_XDG))
        assert path.parent == (
            _state(tmp_path) / journal._repo_id(repo.resolve()) / "guidance"
        )

    def test_reflection_state_is_this_clone_s(self, home: Path, tmp_path: Path) -> None:
        repo = _git_repo(tmp_path / "repo")
        legacy = home / "hypergumbo_lab_notebook" / "guidance_log"
        legacy.mkdir(parents=True)
        (legacy / "stop_hook_state.json").write_text(json.dumps(
            {"last_completed_utc": "2020-01-01T00:00:00Z", "current_branch": "dev"},
        ))
        result = _check_reflection_state(repo, _XDG)
        assert result.status == "ok"
        assert "No reflection state file" in result.message
        # The same file read through a config without the key: stale.
        assert _check_reflection_state(repo, make_test_config()).status == "warn"

    def test_migrate_reads_work_items_from_the_guidance_dir(
        self, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo = _git_repo(tmp_path / "repo")
        agent = repo / ".agent"
        (agent / "tracker").mkdir(parents=True)
        (agent / "tracker" / "config.yaml").write_text(
            yaml.dump(make_test_config_dict(paths={"state_dir": "xdg"})),
        )
        gdir = user_state.guidance_dir("xdg", None, repo)
        gdir.mkdir(parents=True)
        (gdir / "work_items.md").write_text("## Backlog\n- **TODO** Migrated item\n")
        rc = _cmd_migrate(argparse.Namespace(
            tracker_root=str(agent), ledger=str(tmp_path / "none.md"),
            work_items=None, dry_run=True, json=True,
        ))
        assert rc == 0
        assert json.loads(capsys.readouterr().out)["items_created"] == 1

    def test_migrate_without_a_config_asks_for_the_path(
        self, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    ) -> None:
        agent = _git_repo(tmp_path / "repo") / ".agent"
        (agent / "tracker").mkdir(parents=True)
        (agent / "tracker" / "config.yaml").write_text("statuses: [")
        rc = _cmd_migrate(argparse.Namespace(
            tracker_root=str(agent), ledger=None, work_items=None,
            dry_run=True, json=False,
        ))
        assert rc == 1
        err = capsys.readouterr().err
        assert "could not be loaded" in err
        assert "pass --work-items" in err


# ---------------------------------------------------------------------------
# recover reads the root the store wrote to
# ---------------------------------------------------------------------------


def _dropped_op(repo: Path, config: object) -> Path:
    """An op the store mirrored and ``git clean`` then removed from the worktree."""
    store = _store_in(repo, config)
    item_id = store.add(kind="work_item", title="Dropped")
    ops_file = store._ops_dir / f".{item_id}.ops"
    subprocess.run(["git", "-C", str(repo), "clean", "-fdq"], check=True)  # noqa: S607
    assert not ops_file.exists()
    return ops_file


class TestRecoverRoots:
    def test_recover_reads_the_config_root(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None,
    ) -> None:
        repo = _git_repo(tmp_path / "repo")
        ops_file = _dropped_op(repo, _XDG)  # no config file: built-in defaults
        monkeypatch.chdir(repo)
        with pytest.raises(SystemExit) as exc:
            main(["recover"])
        assert exc.value.code == 0
        assert ops_file.is_file()

    def test_unreadable_config_reads_both_default_roots(
        self, home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        mock_agent_uid: None, capsys: pytest.CaptureFixture[str],
    ) -> None:
        repo = _git_repo(tmp_path / "repo")
        ops_file = _dropped_op(repo, make_test_config())  # original root
        (repo / ".agent" / "tracker").mkdir(parents=True)
        (repo / ".agent" / "tracker" / "config.yaml").write_text("statuses: [")
        monkeypatch.chdir(repo)
        with pytest.raises(SystemExit) as exc:
            main(["recover"])
        assert exc.value.code == 0
        assert ops_file.is_file()
        err = capsys.readouterr().err
        assert "recover: the tracker config could not be loaded" in err
        assert "both default journal roots" in err
        assert str(_state(tmp_path) / "journal") in err

    @pytest.mark.parametrize("key", ["state_dir", "guidance_dir"])
    def test_an_unknown_user_s_home_is_a_config_error(
        self, key: str, home: Path, tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch, mock_agent_uid: None,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """``~nosuchuser/x`` cannot be expanded: the config does not load
        (recover then reads both default roots) instead of a traceback."""
        repo = _git_repo(tmp_path / "repo")
        (repo / ".agent" / "tracker").mkdir(parents=True)
        (repo / ".agent" / "tracker" / "config.yaml").write_text(yaml.dump(
            make_test_config_dict(paths={key: "~nosuchuser-htrac/x"})
        ))
        with pytest.raises(ConfigValidationError, match=f"paths.{key}"):
            load_config(repo / ".agent" / "tracker")
        monkeypatch.chdir(repo)
        with pytest.raises(SystemExit) as exc:
            main(["recover"])
        assert exc.value.code == 0
        assert "both default journal roots" in capsys.readouterr().err
        results = run_setup(repo / ".agent", repo)  # reports, does not raise
        assert any(f"paths.{key}" in d for r in results for d in r.details)


# ---------------------------------------------------------------------------
# A fresh repository writes nothing under ~/hypergumbo_lab_notebook
# ---------------------------------------------------------------------------


def _snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    return {
        str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*")) if p.is_file()
    }


def test_fresh_repo_writes_nothing_to_the_notebook(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    mock_human_uid: None, capsys: pytest.CaptureFixture[str],
) -> None:
    """Of the notebook, only this clone's journal entry is read (by
    ``recover``, which restores it), and nothing is written there."""
    repo = _git_repo(tmp_path / "repo")
    rid = journal._repo_id(repo.resolve())
    notebook = home / "hypergumbo_lab_notebook"
    # Another repository's stale reflection state (reading it would show),
    # and a journal entry filed under this clone's id at the original root.
    (notebook / "guidance_log").mkdir(parents=True)
    (notebook / "guidance_log" / "stop_hook_state.json").write_text(json.dumps(
        {"last_completed_utc": "2020-01-01T00:00:00Z", "current_branch": "dev"},
    ))
    planted = (
        notebook / "tracker-ops-journal" / rid
        / ".agent" / "tracker-workspace" / ".ops" / ".WI-planted.ops"
    )
    planted.parent.mkdir(parents=True)
    planted.write_text("- op: create\n  at: '2020-01-01T00:00:00Z'\n")
    before = _snapshot(notebook)
    before_paths = set(notebook.rglob("*"))

    monkeypatch.chdir(repo)
    for argv in (
        ["init"], ["setup"], ["add", "--kind", "work_item", "--title", "T"],
        ["list"], ["guidance"], ["recover"],
    ):
        with pytest.raises(SystemExit):
            main(argv)
    out = capsys.readouterr()

    assert _snapshot(notebook) == before
    assert set(notebook.rglob("*")) == before_paths
    assert "stale" not in out.out + out.err
    restored = repo / ".agent" / "tracker-workspace" / ".ops" / ".WI-planted.ops"
    assert restored.read_text() == planted.read_text()
    assert f"from {notebook / 'tracker-ops-journal' / rid}" in out.err
    # What was written went to the state directory instead.
    journal_dir = _state(tmp_path) / "journal" / rid
    assert any(journal_dir.rglob("*.ops"))
    assert (_state(tmp_path) / rid / "guidance").is_dir()
    assert str(_state(tmp_path) / rid / "guidance") in out.out
