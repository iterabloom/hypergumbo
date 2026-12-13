# SPDX-License-Identifier: MPL-2.0
"""``htrac setup`` with a config the tracker cannot load.

The keys ``setup`` reads (``setup.create_wrapper_scripts``,
``setup.check_engineering_rules``, ``paths``, ``sync``) keep a deployment's
behaviour when ABSENT. A config that cannot be read says nothing about them,
so setup treats them as absent, not as the built-in defaults a fresh
repository gets: an existing repository whose config is broken keeps its
wrapper scripts and its rule check. Each check that follows the config says
that it could not be read, and why.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import yaml

from hypergumbo_tracker.setup import CheckResult, run_setup

_KEYLESS_TEMPLATE = {
    "kinds": {"work_item": {"prefix": "WI"}},
    "statuses": ["todo_hard", "done"],
    "stop_hook": {
        "blocking_statuses": ["todo_hard"],
        "resolved_statuses": ["done"],
    },
}


def _repo(tmp_path: Path, config_yaml: str) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    root = repo / ".agent"
    tracker = root / "tracker"
    for sub in (tracker / ".ops", root / "tracker-workspace" / ".ops",
                root / "tracker-workspace" / "stealth"):
        sub.mkdir(parents=True)
    (tracker / "config.yaml.template").write_text(yaml.dump(_KEYLESS_TEMPLATE))
    (tracker / "config.yaml").write_text(config_yaml)
    return repo, root


def _setup(repo: Path, root: Path) -> dict[str, CheckResult]:
    with patch(
        "hypergumbo_tracker.setup.resolve_actor", return_value=("human", "alice"),
    ):
        results = run_setup(root, repo_root=repo)
    return {r.name: r for r in results}


_ABSENT_NOTE = "(config unreadable: showing the defaults for an absent key)"


def _unreadable_note(result: CheckResult) -> str:
    notes = [d for d in result.details if "could not be read" in d]
    assert len(notes) == 1, result
    return notes[0]


def test_invalid_config_keeps_the_absent_key_behaviour(tmp_path: Path) -> None:
    """The reviewer's repro: a keyless template and ``statuses: []``."""
    repo, root = _repo(tmp_path, "statuses: []\n")
    results = _setup(repo, root)

    wrapper = results["tracker_wrapper"]
    assert (repo / "scripts" / "tracker").is_file()
    assert "is off" not in wrapper.message
    note = _unreadable_note(wrapper)
    assert "'statuses' must be a non-empty list" in note
    assert "setup.create_wrapper_scripts" in note

    agents = results["agents_md"]
    assert any(
        "structural_fix_protocol" in d for d in agents.details
    ), agents.details
    _unreadable_note(agents)

    # The checks that show paths and the sync token from the absent-key
    # values say that is what they show.
    for name in ("recovery_hooks", "reflection_state", "sync_prerequisites"):
        assert _ABSENT_NOTE in results[name].details, results[name]


def test_a_section_of_the_wrong_type_is_reported_too(tmp_path: Path) -> None:
    """Not a ConfigValidationError: the loader fails on ``stop_hook: 5`` itself.

    (Unparseable YAML never gets here: check 6 moves the file aside and copies
    the template in.)
    """
    repo, root = _repo(tmp_path, "statuses: [todo_hard]\nstop_hook: 5\n")
    results = _setup(repo, root)
    assert (repo / "scripts" / "tracker").is_file()
    assert "'int' object has no attribute" in _unreadable_note(
        results["tracker_wrapper"]
    )


def test_a_readable_config_adds_no_note(tmp_path: Path) -> None:
    repo, root = _repo(tmp_path, yaml.dump(_KEYLESS_TEMPLATE))
    results = _setup(repo, root)
    for result in results.values():
        assert not any("could not be read" in d for d in result.details), result
        assert _ABSENT_NOTE not in result.details, result
