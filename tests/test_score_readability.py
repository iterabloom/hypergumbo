# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/score-readability``: the wrapper around ``hypergumbo_core.readability``.

The measures are tested where they live, in
``packages/hypergumbo-core/tests/test_readability.py``. This file pins only
what the wrapper adds: it passes the Python analyzer, so ``mccabe`` and
``params`` are filled, and its command line is the module's.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"

SAMPLE = '''def branchy(a, b):
    if a and b:
        return 1
    return 2
'''


@pytest.fixture(scope="module")
def script():
    loader = importlib.machinery.SourceFileLoader(
        "score_readability", str(SCRIPTS / "score-readability"),
    )
    spec = importlib.util.spec_from_loader("score_readability", loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules["score_readability"] = module
    loader.exec_module(module)
    return module


def test_the_wrapper_passes_the_analyzer(script, tmp_path, capsys) -> None:
    path = tmp_path / "sample.py"
    path.write_text(SAMPLE)
    assert script.main([str(path), "--json"]) == 0
    (fn,) = json.loads(capsys.readouterr().out)["files"][0]["functions"]
    # 1 + if + and: only the analyzer can say this; core alone reports None.
    assert (fn["name"], fn["mccabe"], fn["params"]) == ("branchy", 3, 2)


def test_the_wrapper_keeps_the_exit_codes(script, tmp_path, capsys) -> None:
    path = tmp_path / "sample.py"
    path.write_text(SAMPLE)
    assert script.main([str(path), "--strict", "--max-mccabe", "2"]) == 1
    assert script.main([str(tmp_path / "missing.py")]) == 2
    assert "not a file" in capsys.readouterr().err
