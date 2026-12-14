# SPDX-License-Identifier: MPL-2.0
"""Only the clone's own config or the host-protected one can turn on the
precedence gate; the committed template cannot (owner ruling B, WI-pumal).

The gate sends item titles and a message's ``[[tag]]`` to openrouter.ai.
The template reaches every clone without a ``config.yaml`` and any account
with repository write can edit it, so a template that turns the gate on is
read with the gate off, and the tracker says so in one line, in ``htrac
setup`` and when guidance is generated.
"""
from __future__ import annotations

import copy
import subprocess
from pathlib import Path

import pytest
import yaml

from hypergumbo_tracker import models, protected_config
from hypergumbo_tracker.models import TEMPLATE_GATE_NOTICE, load_config
from hypergumbo_tracker.setup import _check_config_template
from hypergumbo_tracker.stop_hook import generate_guidance


def _gate_on(model: str | None = None) -> str:
    raw = copy.deepcopy(models._DEFAULT_CONFIG_RAW)
    gate: dict[str, object] = {"enabled": True}
    if model is not None:
        gate["model"] = model
    raw.setdefault("stop_hook", {})["precedence_gate"] = gate
    return yaml.safe_dump(raw)


def _tracker(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    root = repo / ".agent"
    (root / "tracker" / ".ops").mkdir(parents=True)
    (root / "tracker-workspace" / ".ops").mkdir(parents=True)
    (root / "tracker-workspace" / "stealth").mkdir(parents=True)
    return root


@pytest.fixture()
def unprotected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        protected_config, "PROTECTED_ROOT", tmp_path / "absent-root"
    )


def test_a_template_that_turns_the_gate_on_leaves_it_off_and_says_so(
    tmp_path: Path, unprotected: None, capsys: pytest.CaptureFixture
) -> None:
    root = _tracker(tmp_path)
    (root / "tracker" / "config.yaml.template").write_text(_gate_on())
    config = load_config(root / "tracker")
    assert config.precedence_gate_enabled is False
    assert config.notices == (TEMPLATE_GATE_NOTICE,)

    check = _check_config_template(root)
    assert check.status == "warn"
    assert check.message == TEMPLATE_GATE_NOTICE

    generate_guidance(root, guidance_dir=tmp_path / "guidance")
    err = capsys.readouterr().err
    assert err.count(TEMPLATE_GATE_NOTICE) == 1


def test_the_template_may_still_name_the_model(
    tmp_path: Path, unprotected: None
) -> None:
    root = _tracker(tmp_path)
    (root / "tracker" / "config.yaml.template").write_text(
        _gate_on(model="some/model"))
    assert load_config(root / "tracker").precedence_gate_model == "some/model"


def test_the_clones_own_config_turns_it_on(
    tmp_path: Path, unprotected: None, capsys: pytest.CaptureFixture
) -> None:
    root = _tracker(tmp_path)
    (root / "tracker" / "config.yaml.template").write_text(_gate_on())
    (root / "tracker" / "config.yaml").write_text(_gate_on())
    config = load_config(root / "tracker")
    assert config.precedence_gate_enabled is True
    assert config.notices == ()
    assert _check_config_template(root).status == "ok"
    generate_guidance(root, guidance_dir=tmp_path / "guidance")
    assert TEMPLATE_GATE_NOTICE not in capsys.readouterr().err


def test_the_protected_config_turns_it_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _tracker(tmp_path)
    (root / "tracker" / "config.yaml.template").write_text(_gate_on())
    host = tmp_path / "etc-hypergumbo-tracker"
    target = host / protected_config.legible_repo_id(root.parent) / "config.yaml"
    target.parent.mkdir(parents=True)
    target.write_text(_gate_on())
    monkeypatch.setattr(protected_config, "PROTECTED_ROOT", host)
    config = load_config(root / "tracker")
    assert config.precedence_gate_enabled is True
    assert config.notices == ()


def test_a_template_with_the_gate_off_says_nothing(
    tmp_path: Path, unprotected: None
) -> None:
    root = _tracker(tmp_path)
    (root / "tracker" / "config.yaml.template").write_text(
        yaml.safe_dump(models._DEFAULT_CONFIG_RAW))
    assert load_config(root / "tracker").notices == ()
    assert _check_config_template(root).status == "ok"


def test_a_config_that_cannot_load_leaves_the_check_to_the_others(
    tmp_path: Path, unprotected: None
) -> None:
    root = _tracker(tmp_path)
    (root / "tracker" / "config.yaml.template").write_text(
        "statuses: []\n")
    assert _check_config_template(root).status == "ok"
