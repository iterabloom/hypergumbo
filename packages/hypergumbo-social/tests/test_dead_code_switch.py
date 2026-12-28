# SPDX-License-Identifier: AGPL-3.0-or-later
"""social dead-code: dead-code-maybe without, then with, the community files."""

from __future__ import annotations

import json

import pytest

from hypergumbo_social import cli, experiment
from hypergumbo_social.paths import catalogue_home

PULLED = "provenance: community\nid: flask\n"
VOUCHED = "id: flask\n"  # a pulled file whose provenance line the user deleted


class FakeRunner:
    """Candidate b disappears, and d appears, while a community file is present."""

    def __init__(self):
        self.seen = []

    def __call__(self, repo, config, seeds):
        home = config / "hypergumbo"
        files = sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if p.is_file())
        self.seen.append((seeds, files))
        base = [{"id": "a", "path": "m.py", "name": "a"}]
        if any("pulled" in f for f in files):
            return base + [{"id": "d", "path": "o.py", "name": "d"}]
        return base + [{"id": "b", "path": "m.py", "name": "b"}]


@pytest.fixture
def home(xdg):
    home = catalogue_home()
    (home / "frameworks.d").mkdir(parents=True)
    (home / "social").mkdir()
    (home / "social" / "identity.private.key").write_text("secret\n")
    (home / "frameworks.d" / "00-social--aaaaaaaa--pulled.yaml").write_text(PULLED)
    (home / "frameworks.d" / "00-social--bbbbbbbb--vouched.yaml").write_text(VOUCHED)
    (home / "frameworks.d" / "mine.yaml").write_text("id: mine\n")
    (home / "frameworks.d" / "broken.yaml").write_text("id: [unclosed\n")
    (home / "config.toml").write_text("x = 1\n")
    return home


def test_without_community_differs_by_the_community_files_alone(home, tmp_path):
    runner = FakeRunner()
    outcome = experiment.without_community(tmp_path, home, "all", runner=runner)
    (_, without), (_, with_them) = runner.seen
    assert outcome.left_out == ["frameworks.d/00-social--aaaaaaaa--pulled.yaml"]
    assert set(with_them) - set(without) == set(outcome.left_out)
    # vouched, the user's own, an unreadable file and config.toml stay in both
    assert {"frameworks.d/00-social--bbbbbbbb--vouched.yaml", "frameworks.d/mine.yaml",
            "frameworks.d/broken.yaml", "config.toml"} <= set(without)
    assert not any(f.startswith("social/") for f in with_them)
    assert outcome.removed == [("b", "m.py:b")] and outcome.added == [("d", "o.py:d")]
    assert [f["tier"] for f in outcome.catalogue] == ["yours"] * 3
    assert (home / "frameworks.d" / "00-social--aaaaaaaa--pulled.yaml").read_text() == PULLED


def test_a_top_level_community_file_is_left_out_too(xdg, tmp_path):
    home = catalogue_home()
    home.mkdir(parents=True)
    (home / "stray.yaml").write_text(PULLED)
    runner = FakeRunner()
    outcome = experiment.without_community(tmp_path, home, "all", runner=runner)
    assert outcome.left_out == ["stray.yaml"]
    (_, without), (_, with_them) = runner.seen
    assert without == [] and with_them == ["stray.yaml"]


def test_nothing_runs_without_a_community_file(xdg, tmp_path):
    def never(repo, config, seeds):
        raise AssertionError("ran")

    outcome = experiment.without_community(tmp_path, tmp_path / "none", "all", runner=never)
    assert outcome.left_out == [] and outcome.before == {} and outcome.after == {}


def run(capsys, *argv):
    code = cli.main(list(argv), ask=lambda prompt: "n")
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_command_lists_what_the_community_files_change(home, tmp_path, capsys,
                                                         monkeypatch):
    runner = FakeRunner()
    monkeypatch.setattr(experiment, "run_dead_code", runner)
    code, out, err = run(capsys, "dead-code", str(tmp_path))
    assert code == 0, err
    assert "  frameworks.d/00-social--aaaaaaaa--pulled.yaml" in out
    assert "without them 2 candidates, with them 2: 1 hidden by them, 1 added by them" in out
    assert "hidden   m.py:b" in out and "added    o.py:d" in out
    assert runner.seen[0][0] == "entrypoints"
    code, out, _ = run(capsys, "dead-code", str(tmp_path), "--format", "json", "--seeds", "all")
    shown = json.loads(out)
    assert code == 0 and shown["seeds"] == "all"
    assert shown["left_out"] == ["frameworks.d/00-social--aaaaaaaa--pulled.yaml"]
    assert shown["hidden_by_them"] == [{"id": "b", "label": "m.py:b"}]
    assert shown["added_by_them"] == [{"id": "d", "label": "o.py:d"}]
    assert [c["id"] for c in shown["without"]] == ["a", "b"]


def test_the_command_says_when_there_is_nothing_to_compare(xdg, tmp_path, capsys):
    code, out, _ = run(capsys, "dead-code", str(tmp_path))
    assert code == 0 and "nothing ran" in out
    code, out, _ = run(capsys, "dead-code", str(tmp_path), "--format", "json")
    assert code == 0 and json.loads(out)["left_out"] == []


def test_the_command_needs_a_repo_and_a_working_analysis(home, tmp_path, capsys,
                                                         monkeypatch):
    code, _, err = run(capsys, "dead-code", str(tmp_path / "nope"))
    assert code == 2 and "not a directory" in err

    def broken(repo, config, seeds):
        raise experiment.ExperimentError("dead-code-maybe failed: boom")

    monkeypatch.setattr(experiment, "run_dead_code", broken)
    code, _, err = run(capsys, "dead-code", str(tmp_path))
    assert code == 1 and "boom" in err
