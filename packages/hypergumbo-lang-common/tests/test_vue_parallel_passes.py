# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Vue analyzer shares its files among forked workers and gives the
serial output: symbols, component edges, the failed-file record of a file
whose reading raised, and the counts of files read and skipped."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.vue import VueAnalyzer

FILES = {
    "src/App.vue": "<template>\n  <div v-if=\"ok\"><MyButton @click=\"go\" /></div>\n"
                   "  <Missing />\n</template>\n<script>\nimport MyButton from './MyButton.vue'\n"
                   "export default { props: ['title'] }\n</script>\n",
    "src/MyButton.vue": "<template>\n  <button><slot name=\"label\" /></button>\n</template>\n"
                        "<style scoped>\nbutton { color: red; }\n</style>\n",
    "src/bad.vue": "<template>\n  <p v-for=\"x in xs\">{{ x }}</p>\n</template>\n",
    "src/Card.vue": "<template>\n  <span v-if=\"a\"></span><span v-if=\"b\"></span>\n"
                    "  <MyButton />\n</template>\n<script setup>\n"
                    "import MyButton from './MyButton.vue'\n</script>\n",
}


def test_forked_files_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    real = VueAnalyzer._extract_template_content

    def broken(self, node, path, *rest):
        if path.name == "bad.vue":
            raise RuntimeError("broken template")
        return real(self, node, path, *rest)

    monkeypatch.setattr(VueAnalyzer, "_extract_template_content", broken)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = VueAnalyzer().analyze(tmp_path)
    serial = output_of(result)
    assert [f["path"] for f in result.run.failed_files] == ["src/bad.vue"]
    assert (result.run.files_analyzed, result.run.files_skipped) == (3, 1)
    assert not any(s.path == "src/bad.vue" for s in result.symbols)
    assert sorted(e.is_resolved for e in result.edges) == [False, True, True]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = VueAnalyzer().analyze(tmp_path)
        assert output_of(forked) == serial
        assert (forked.run.files_analyzed, forked.run.files_skipped) == (3, 1)
