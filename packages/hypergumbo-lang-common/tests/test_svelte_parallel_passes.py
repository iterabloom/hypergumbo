# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Svelte analyzer shares its files among forked workers and gives the
serial output: symbols, component edges, the failed-file record of a file
whose reading raised, and the counts of files read and skipped."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_common.svelte as svelte
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.svelte import SvelteAnalyzer

FILES = {
    "src/App.svelte": "<script>\n  import Button from './Button.svelte';\n</script>\n"
                      "{#if ok}\n  <Button on:click={go} />\n{/if}\n<Missing />\n",
    "src/Button.svelte": '<button on:click><slot name="label" /></button>\n',
    "src/bad.svelte": "<div>{#each xs as x}<p>{x}</p>{/each}</div>\n",
    "src/Card.svelte": "<script>\n  import { Button } from './Button.svelte';\n</script>\n"
                       "<div><Button /><slot /></div>\n",
}


def test_forked_files_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    real = svelte._extract_control_block

    def broken(node, path, *rest):
        if path.name == "bad.svelte":
            raise RuntimeError("broken block")
        return real(node, path, *rest)

    monkeypatch.setattr(svelte, "_extract_control_block", broken)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = SvelteAnalyzer().analyze(tmp_path)
    serial = output_of(result)
    assert [f["path"] for f in result.run.failed_files] == ["src/bad.svelte"]
    assert (result.run.files_analyzed, result.run.files_skipped) == (3, 1)
    assert not any(s.path == "src/bad.svelte" for s in result.symbols)
    assert sorted(e.is_resolved for e in result.edges) == [False, True, True]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = SvelteAnalyzer().analyze(tmp_path)
        assert output_of(forked) == serial
        assert (forked.run.files_analyzed, forked.run.files_skipped) == (3, 1)
