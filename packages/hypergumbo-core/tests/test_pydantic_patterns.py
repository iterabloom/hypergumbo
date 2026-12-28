# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shipped pydantic file: model hooks pydantic calls are entrypoints.

Pydantic runs a model's validators and serializers itself, so nothing in a
project calls them. These tests pin the decorator names the file matches, and
that dead-code-maybe stops listing a private hook (and the helper only it
calls) once pydantic is detected.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/frameworks/pydantic.yaml

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core.framework_patterns import (
    clear_pattern_cache,
    load_framework_patterns,
    match_patterns,
)
from hypergumbo_core.ir import Span, Symbol


def _method(decorator: str) -> Symbol:
    return Symbol(
        id=f"test:models.py:5:M.hook_{decorator}:method", name="M.hook", kind="method",
        language="python", path="models.py", span=Span(5, 7, 0, 0),
        meta={"decorators": [{"name": decorator, "args": [], "kwargs": {}}]},
    )


@pytest.mark.parametrize("decorator", [
    "field_validator", "model_validator", "validator", "root_validator",
    "field_serializer", "model_serializer", "pydantic.field_validator",
])
def test_every_hook_decorator_is_an_event_handler(decorator: str) -> None:
    clear_pattern_cache()
    pattern_def = load_framework_patterns("pydantic")
    assert pattern_def is not None
    assert [r["concept"] for r in match_patterns(_method(decorator), [pattern_def])] == [
        "event_handler"]


@pytest.mark.parametrize("decorator", ["computed_field", "my_validator", "validator.x"])
def test_other_decorators_are_not_matched(decorator: str) -> None:
    clear_pattern_cache()
    pattern_def = load_framework_patterns("pydantic")
    assert pattern_def is not None
    assert match_patterns(_method(decorator), [pattern_def]) == []


def _repo(root: Path, *, declares_pydantic: bool) -> Path:
    root.mkdir()
    if declares_pydantic:
        (root / "requirements.txt").write_text("pydantic==2.11.4\n")
    (root / "models.py").write_text(
        "from pydantic import BaseModel, field_validator\n\n\n"
        "def _clean(v):\n    return v.strip()\n\n\n"
        "class Settings(BaseModel):\n"
        "    name: str\n\n"
        "    @field_validator('name')\n"
        "    @classmethod\n"
        "    def _strip_name(cls, v):\n"
        "        return _clean(v)\n"
    )
    (root / "main.py").write_text(
        "from models import Settings\n\n\n"
        "def main():\n    print(Settings(name=' hi '))\n\n\n"
        "if __name__ == '__main__':\n    main()\n"
    )
    return root


def _strict_view(repo: Path, capsys: pytest.CaptureFixture[str]) -> dict:
    from hypergumbo_core.cli import main

    clear_pattern_cache()
    assert main(["dead-code-maybe", str(repo), "--seeds", "entrypoints",
                 "--format", "json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_a_hook_and_its_helper_are_reached_once_pydantic_is_detected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    # Control: pydantic not declared, so the file is not loaded and the hook
    # is held back as having no caller.
    without = _strict_view(_repo(tmp_path / "plain", declares_pydantic=False), capsys)
    assert [c["name"] for c in without["no_call_evidence_withheld"]] == [
        "Settings._strip_name"]
    detected = _strict_view(_repo(tmp_path / "uses", declares_pydantic=True), capsys)
    summary = detected["summary"]
    assert summary["reachable_functions"] == summary["total_production_functions"] == 3
    assert detected["dead_candidates"] == [] and detected["no_call_evidence_withheld"] == []
