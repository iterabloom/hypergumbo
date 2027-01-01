# SPDX-License-Identifier: MPL-2.0
"""Which account patterns decide "agent", and from which file.

``resolve_actor`` turns the OS account into a role by matching it against
``actor_resolution.agent_usernames``. Every caller must take those patterns
from the file ``load_config`` reads (``authority.config_source``): the
host-protected config when the host has opted in, and never the in-repo file
then. A caller that read the in-repo file on its own let the agent account
pass ``init``'s check by writing a config whose patterns match nobody
(WI-furub).
"""
from __future__ import annotations

import ast
import copy
import subprocess
from pathlib import Path

import pytest
import yaml

from hypergumbo_tracker import models, protected_config
from hypergumbo_tracker.cli import main
from hypergumbo_tracker.authority import agent_patterns_for, config_source
from hypergumbo_tracker.models import (
    load_config,
)

SRC = Path(__file__).resolve().parents[1] / "src" / "hypergumbo_tracker"

NOBODY = "actor_resolution:\n  agent_usernames: ['nobody_matches_*']\n"


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    (repo / ".agent" / "tracker").mkdir(parents=True)
    return repo


@pytest.fixture()
def protected_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A host that has opted in, with no config for any repository yet."""
    root = tmp_path / "etc-hypergumbo-tracker"
    root.mkdir()
    monkeypatch.setattr(protected_config, "PROTECTED_ROOT", root)
    return root


@pytest.fixture()
def unprotected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        protected_config, "PROTECTED_ROOT", tmp_path / "absent-root"
    )


def _protect(repo: Path, root: Path, text: str) -> Path:
    target = root / protected_config.legible_repo_id(repo) / "config.yaml"
    target.parent.mkdir(parents=True)
    target.write_text(text)
    return target


class TestTheFilePatternsComeFrom:
    def test_a_protected_host_never_reads_the_in_repo_config(
        self, tmp_path: Path, protected_root: Path
    ) -> None:
        repo = _repo(tmp_path)
        (repo / ".agent" / "tracker" / "config.yaml").write_text(NOBODY)
        assert agent_patterns_for(repo / ".agent" / "tracker") == ["*_agent"]

    def test_a_protected_host_reads_the_protected_config(
        self, tmp_path: Path, protected_root: Path
    ) -> None:
        repo = _repo(tmp_path)
        (repo / ".agent" / "tracker" / "config.yaml").write_text(NOBODY)
        _protect(repo, protected_root,
                 "actor_resolution:\n  agent_usernames: ['bot-*']\n")
        assert agent_patterns_for(repo / ".agent" / "tracker") == ["bot-*"]

    def test_unprotected_it_is_config_then_template_then_default(
        self, tmp_path: Path, unprotected: None
    ) -> None:
        repo = _repo(tmp_path)
        d = repo / ".agent" / "tracker"
        assert agent_patterns_for(d) == ["*_agent"]
        (d / "config.yaml.template").write_text(
            "actor_resolution:\n  agent_usernames: ['tpl-*']\n")
        assert agent_patterns_for(d) == ["tpl-*"]
        (d / "config.yaml").write_text(
            "actor_resolution:\n  agent_usernames: ['cfg-*']\n")
        assert agent_patterns_for(d) == ["cfg-*"]

    @pytest.mark.parametrize("text", [
        "{[not: valid",
        "- a list\n",
        "actor_resolution: nope\n",
        "actor_resolution:\n  agent_usernames: []\n",
        "actor_resolution:\n  agent_usernames: 'bot-*'\n",
    ])
    def test_an_unusable_file_gives_the_default(
        self, tmp_path: Path, unprotected: None, text: str
    ) -> None:
        repo = _repo(tmp_path)
        (repo / ".agent" / "tracker" / "config.yaml").write_text(text)
        assert agent_patterns_for(repo / ".agent" / "tracker") == ["*_agent"]

    def test_an_unreadable_file_gives_the_default(
        self, tmp_path: Path, unprotected: None
    ) -> None:
        repo = _repo(tmp_path)
        (repo / ".agent" / "tracker" / "config.yaml").mkdir()  # open() fails
        assert agent_patterns_for(repo / ".agent" / "tracker") == ["*_agent"]

    def test_two_protected_configs_for_one_repo_give_the_default(
        self, tmp_path: Path, protected_root: Path
    ) -> None:
        repo = _repo(tmp_path)
        (repo / ".agent" / "tracker" / "config.yaml").write_text(NOBODY)
        first = _protect(repo, protected_root, NOBODY)
        second = first.parent.with_name(first.parent.name + "-copy")
        second.mkdir()
        (second / "config.yaml").write_text(NOBODY)
        assert agent_patterns_for(repo / ".agent" / "tracker") == ["*_agent"]

    def test_load_config_reads_the_same_file(
        self, tmp_path: Path, protected_root: Path
    ) -> None:
        repo = _repo(tmp_path)
        d = repo / ".agent" / "tracker"
        with pytest.raises(protected_config.ProtectedConfigError):
            config_source(d)
        raw = copy.deepcopy(models._DEFAULT_CONFIG_RAW)
        raw["actor_resolution"] = {"agent_usernames": ["bot-*"]}
        protected = _protect(repo, protected_root, yaml.safe_dump(raw))
        assert config_source(d) == protected
        assert load_config(d).agent_usernames == agent_patterns_for(d) == ["bot-*"]


class TestInitOnAProtectedHost:
    def test_the_agent_cannot_pass_init_by_writing_an_in_repo_config(
        self, tmp_path: Path, protected_root: Path, mock_agent_uid: None,
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture,
    ) -> None:
        """WI-furub's repro: refused, then refused again after the write."""
        repo = _repo(tmp_path)
        monkeypatch.chdir(repo)
        with pytest.raises(SystemExit) as first:
            main(["init"])
        assert first.value.code == 1
        (repo / ".agent" / "tracker" / "config.yaml").write_text(NOBODY)
        with pytest.raises(SystemExit) as second:
            main(["init"])
        assert second.value.code == 1
        assert "requires a person" in capsys.readouterr().err
        assert not (repo / ".agent" / "tracker" / ".ops").exists()


def _resolve_actor_calls() -> list[tuple[str, int, ast.Call]]:
    calls = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "resolve_actor"
            ):
                calls.append((path.name, node.lineno, node))
    return calls


def _from_the_loaded_config(arg: ast.expr) -> bool:
    """``<x>.config.agent_usernames`` or ``<x>._config.agent_usernames``: the
    TrackerConfig ``load_config`` returned."""
    return (
        isinstance(arg, ast.Attribute)
        and arg.attr == "agent_usernames"
        and isinstance(arg.value, ast.Attribute)
        and arg.value.attr in ("config", "_config")
    )


def _from_agent_patterns_for(arg: ast.expr) -> bool:
    return (
        isinstance(arg, ast.Call)
        and isinstance(arg.func, ast.Name)
        and arg.func.id == "agent_patterns_for"
    )


def test_every_caller_takes_its_patterns_from_the_config_chain() -> None:
    """A new caller cannot read the patterns from a file of its own choosing,
    or fall back to resolve_actor's built-in default."""
    calls = _resolve_actor_calls()
    assert len(calls) >= 10, "the scan found too few callers to mean anything"
    stray = [
        f"{name}:{line}"
        for name, line, call in calls
        if len(call.args) != 1
        or call.keywords
        or not (
            _from_the_loaded_config(call.args[0])
            or _from_agent_patterns_for(call.args[0])
        )
    ]
    assert stray == []
