# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/check-installed-backends``: what it counts as an answer, and how it ends.

The real programs run in ``.woodpecker/installed-backends.yml``. Here the survey
is a stand-in, so what is tested is that a missing answer cannot pass.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def check(monkeypatch):
    import sys

    loader = importlib.machinery.SourceFileLoader("check_installed_backends", str(ROOT / "scripts/check-installed-backends"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))  # type: ignore[arg-type]
    monkeypatch.setitem(sys.modules, loader.name, module)
    loader.exec_module(module)
    return module


def _survey(sample, *, origin=("scip",), line=None, caller=None):
    return {
        "nodes": [
            {"id": "a", "name": caller or sample.caller, "path": "use", "span": {"start_line": 1}},
            {"id": "b", "name": "area", "path": "x/" + sample.callee_file,
             "span": {"start_line": line or sample.callee_line}},
        ],
        "edges": [{"type": "imports", "src": "a", "dst": "b"}, {"type": "calls", "src": "a", "dst": "gone"},
                  {"type": "calls", "src": "a", "dst": "b", "origin": list(origin)}],
    }


def test_only_the_right_method_from_the_backend_counts(check) -> None:
    for sample in check.SAMPLES.values():
        assert check.found(_survey(sample), sample)
        assert not check.found(_survey(sample, origin=("python",)), sample), "the built-in analyzer's answer"
        assert not check.found(_survey(sample, line=1), sample), "the other class's method"
        assert not check.found(_survey(sample, caller="other"), sample)


def test_each_sample_names_the_line_of_the_second_class(check) -> None:
    for name, sample in check.SAMPLES.items():
        lines = sample.files[sample.callee_file].splitlines()
        assert "area" in lines[sample.callee_line - 1], name


@pytest.mark.parametrize("survey_works, install_works, expected", [(True, True, 0), (False, True, 1), (True, False, 1)])
def test_a_missing_answer_or_a_failed_install_fails(check, monkeypatch, capsys, survey_works, install_works, expected) -> None:
    started = []

    def run(argv, **kwargs):
        started.append(argv)
        if "install-backend" in argv:
            assert kwargs["env"]["XDG_DATA_HOME"], "a fresh copy, never the user's"
            return subprocess.CompletedProcess(argv, 0 if install_works else 1)
        if "survey" in argv and survey_works:
            sample = check.SAMPLES[argv[argv.index("--backend") + 1]]
            Path(argv[argv.index("--out") + 1]).write_text(json.dumps(_survey(sample)))
        return subprocess.CompletedProcess(argv, 0, "", "why it failed")

    monkeypatch.setattr(check.subprocess, "run", run)
    assert check.main([]) == expected
    if expected and install_works:
        assert "THE CALL IS MISSING" in capsys.readouterr().out
    started.clear()
    check.main(["--keep-installed", "scip-python"])
    assert not any("install-backend" in argv for argv in started)
    with pytest.raises(SystemExit):
        check.main(["gopls"])


def test_the_job_runs_it(check) -> None:
    assert "python scripts/check-installed-backends" in (ROOT / ".woodpecker/installed-backends.yml").read_text()
