# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PHP analyzer runs every step of a file (symbols, edges, Laravel
routes) in forked workers and gives the serial output; a file whose symbol
step raises is skipped and recorded as a serial run records it."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_mainstream.php as php
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.php import PHPAnalyzer

FILES = {
    "src/Greeter.php": "<?php\nnamespace App;\nclass Greeter {\n  public function hi() { return helper(); }\n}\n",
    "src/helpers.php": "<?php\nfunction helper() { return 1; }\n",
    "src/Broken.php": "<?php\nclass Broken { function f() {} }\n",
    "routes/web.php": "<?php\nuse App\\Greeter;\nRoute::get('/hi', [Greeter::class, 'hi']);\n",
}


def test_forked_steps_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    real = php._extract_symbols

    def broken(tree, source, file_path, *rest, **kw):
        if file_path.name == "Broken.php":
            raise RuntimeError("broken symbols")
        return real(tree, source, file_path, *rest, **kw)

    monkeypatch.setattr(php, "_extract_symbols", broken)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = PHPAnalyzer().analyze(tmp_path)
    assert result.run.files_skipped == 1 and result.run.files_analyzed == 3
    assert [f["path"] for f in result.run.failed_files] == ["src/Broken.php"]
    serial = output_of(result)
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(PHPAnalyzer().analyze(tmp_path)) == serial
