# SPDX-License-Identifier: AGPL-3.0-or-later
"""The SCSS analyzer shares its files among forked workers and gives the
serial output: an ``@include`` of a mixin another file defined resolves to
the mixin the files before it defined last, as a serial run resolves it,
and a file whose reading raises midway keeps what it had read."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_common.scss as scss
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.scss import ScssAnalyzer

FILES = {
    "a/base.scss": "@mixin pad { padding: 1px; }\n@mixin late { color: red; }\n",
    "b/bad.scss": "@mixin pad { padding: 2px; }\n.x { @include pad; }\n.y { @include late; }\n",
    "c/uses.scss": ".z { @include pad; @include late; @include nowhere; }\n",
    "d/again.scss": ".w { @include late; }\n@mixin late { color: blue; }\n.v { @include late; }\n",
    "e/last.scss": ".u { @include late; @include pad; }\n",
}


def test_forked_files_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    real = scss._extract_rule_set

    def broken(node, path, *rest):
        if path.name == "bad.scss" and node.start_point[0] == 2:
            raise RuntimeError("broken rule set")
        return real(node, path, *rest)

    monkeypatch.setattr(scss, "_extract_rule_set", broken)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = ScssAnalyzer().analyze(tmp_path)
    serial = output_of(result)
    # The broken file's symbols are lost, its mixin and first include kept.
    assert [f["path"] for f in result.run.failed_files] == ["b/bad.scss"]
    assert result.run.files_analyzed == 4
    assert not any(s.path == "b/bad.scss" for s in result.symbols)
    dst = {(e.src.split(":")[1], e.line, e.meta["mixin_name"]): e.dst for e in result.edges}
    assert dst[("b/bad.scss", 2, "pad")].startswith("scss:b/bad.scss:")
    assert dst[("c/uses.scss", 1, "pad")].startswith("scss:b/bad.scss:")
    assert dst[("c/uses.scss", 1, "late")].startswith("scss:a/base.scss:")
    assert dst[("d/again.scss", 1, "late")].startswith("scss:a/base.scss:")
    assert dst[("d/again.scss", 3, "late")].startswith("scss:d/again.scss:")
    assert dst[("e/last.scss", 1, "late")].startswith("scss:d/again.scss:")
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(ScssAnalyzer().analyze(tmp_path)) == serial
