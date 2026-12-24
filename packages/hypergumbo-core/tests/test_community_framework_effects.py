# SPDX-License-Identifier: AGPL-3.0-or-later
"""dead-code-maybe lists what each community framework file in the user's
channel keeps reachable (ADR-0069, owner ruling of 2026-12-20)."""
# covers: packages/hypergumbo-core/src/hypergumbo_core/community_framework_effects.py

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core.community_framework_effects import kept_reachable_by_community_files
from hypergumbo_core.framework_patterns import clear_pattern_cache

_APP = (
    "from flask import Flask\n\n"
    "app = Flask(__name__)\n\n\n"
    "def _helper():\n    return 1\n\n\n"
    "@app.zz_hook\n"
    "def hook():\n    return _helper()\n\n\n"
    "@app.route('/')\n"
    "def index():\n    return 'ok'\n"
)

_HOOK_FILE = (
    "provenance: community\nid: flask\nlanguage: python\n"
    "patterns:\n  - concept: event_handler\n    decorator: '^app\\.zz_hook$'\n"
)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    root = tmp_path / "repo"
    root.mkdir()
    (root / "requirements.txt").write_text("flask==3.0.0\n")
    (root / "app.py").write_text(_APP)
    clear_pattern_cache()
    yield root
    clear_pattern_cache()


def _channel(tmp_path: Path, name: str, body: str) -> None:
    channel = tmp_path / "config" / "hypergumbo" / "frameworks.d"
    channel.mkdir(parents=True, exist_ok=True)
    (channel / name).write_text(body)


def _run(repo: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> str:
    from hypergumbo_core.cli import main

    clear_pattern_cache()
    assert main(["dead-code-maybe", str(repo), "--seeds", "entrypoints", *extra]) == 0
    return capsys.readouterr().out


def test_with_no_community_file_the_list_is_empty(repo, capsys) -> None:
    out = json.loads(_run(repo, capsys, "--format", "json"))
    assert out["community_frameworks"] == [] and out["community_frameworks_together"] == []
    assert out["summary"]["kept_reachable_by_community_frameworks"] == 0
    assert {c["name"] for c in out["dead_candidates"]} >= {"hook", "_helper"}


def test_a_community_file_takes_effect_and_says_what_it_keeps(repo, tmp_path, capsys) -> None:
    _channel(tmp_path, "00-social--aaaaaaaa--bbbbbbbb.yaml", _HOOK_FILE)
    out = json.loads(_run(repo, capsys, "--format", "json"))
    assert not {"hook", "_helper"} & {c["name"] for c in out["dead_candidates"]}
    (entry,) = out["community_frameworks"]
    assert entry["file"] == "00-social--aaaaaaaa--bbbbbbbb.yaml"
    assert entry["framework"] == "flask"
    assert sorted(k["name"] for k in entry["kept_reachable"]) == ["_helper", "hook"]
    assert out["summary"]["kept_reachable_by_community_frameworks"] == 2
    assert sorted(k["name"] for k in out["community_frameworks_together"]) == [
        "_helper", "hook"]
    text = _run(repo, capsys)
    assert "kept reachable by community file frameworks.d/00-social--aaaaaaaa--bbbbbbbb.yaml" in text
    assert "hook  app.py" in text


def test_a_file_that_repeats_a_shipped_row_keeps_nothing(repo, tmp_path, capsys) -> None:
    """The route stays an entrypoint through the shipped flask row, so taking
    the community copy back changes nothing."""
    _channel(tmp_path, "dup.yaml", (
        "provenance: community\nid: flask\nlanguage: python\n"
        "patterns:\n  - concept: route\n    decorator: '^app\\.route$'\n"))
    out = json.loads(_run(repo, capsys, "--format", "json"))
    assert out["community_frameworks"] == [
        {"file": "dup.yaml", "framework": "flask", "kept_reachable": []}]
    assert out["community_frameworks_together"] == []


def test_files_that_match_nothing_or_name_no_framework_are_listed_empty(
    repo, tmp_path, capsys,
) -> None:
    _channel(tmp_path, "nothing.yaml", (
        "provenance: community\nid: flask\nlanguage: python\n"
        "patterns:\n  - concept: event_handler\n    decorator: '^never$'\n"))
    _channel(tmp_path, "noid.yaml", (
        "provenance: community\nlanguage: python\n"
        "patterns:\n  - concept: event_handler\n    decorator: '^app\\.zz_hook$'\n"))
    _channel(tmp_path, "mine.yaml", "id: other\nlanguage: python\npatterns: []\n")
    out = json.loads(_run(repo, capsys, "--format", "json"))
    assert [(f["file"], f["kept_reachable"]) for f in out["community_frameworks"]] == [
        ("noid.yaml", []), ("nothing.yaml", [])]


def test_many_kept_callables_are_cut_to_ten_in_text(repo, tmp_path, capsys) -> None:
    helpers = "".join(f"def _h{i}():\n    return {i}\n\n\n" for i in range(12))
    calls = " + ".join(f"_h{i}()" for i in range(12))
    (repo / "app.py").write_text(_APP.replace(
        "def hook():\n    return _helper()", f"def hook():\n    return {calls}") + "\n\n" + helpers)
    _channel(tmp_path, "hooks.yaml", _HOOK_FILE)
    text = _run(repo, capsys)
    assert "frameworks.d/hooks.yaml (flask): 13" in text and "... and 3 more" in text


def test_the_function_answers_nothing_without_channel_files(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert kept_reachable_by_community_files(
        [], [], detect_seeds=lambda s, e: set(), other_seeds=set(),
        walk=lambda seeds: seeds, reachable=set(), production=[]) == ([], [])


def test_two_files_that_both_mark_a_callable_each_keep_nothing_alone(
    repo, tmp_path, capsys,
) -> None:
    """Taking either file back leaves the other's row in place, so neither
    alone keeps the hook reachable; the list says what removing one file does."""
    _channel(tmp_path, "a.yaml", _HOOK_FILE)
    _channel(tmp_path, "b.yaml", _HOOK_FILE.replace("zz_hook$", "zz_.*$"))
    out = json.loads(_run(repo, capsys, "--format", "json"))
    assert not {"hook", "_helper"} & {c["name"] for c in out["dead_candidates"]}
    assert [f["kept_reachable"] for f in out["community_frameworks"]] == [[], []]
    # Together they keep both alive, and the output says so.
    assert sorted(k["name"] for k in out["community_frameworks_together"]) == [
        "_helper", "hook"]
    assert out["summary"]["kept_reachable_by_community_frameworks"] == 2
    text = _run(repo, capsys)
    assert "kept reachable by community framework files together: 2" in text
