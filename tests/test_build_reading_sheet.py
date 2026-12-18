# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/build-reading-sheet``: the allowlist's entries beside the call lines the scan found.

A small allowlist and a hand-written scan listing, so every rule of the script's
docstring is seen on a case that can be read whole: which entries, in what order,
with which claims, and when the allowlist and the scan disagree.
"""

# covers: scripts/build-reading-sheet
from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load():
    loader = importlib.machinery.SourceFileLoader("build_reading_sheet", str(SCRIPTS / "build-reading-sheet"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("build_reading_sheet", loader))
    loader.exec_module(module)
    return module


sheet = _load()

ALLOWLIST = {"version": 1, "modules": {
    "hypergumbo_core.fetch": {"zone": "install", "commands": ["install-x", "add-extras"], "sites": [
        {"function": "get", "primitive": "urllib.request.urlopen", "family": "network",
         "target": "example.invalid | pinned", "purpose": "download\nthe archive"},
        {"function": "save", "primitive": "*.write_bytes", "family": "fs_write", "count": 2, "purpose": "write it"},
    ]},
    "hypergumbo_core.safety_zones": {"sites": [
        {"function": "cache_write", "primitive": "*.write_text", "family": "fs_write", "zone": "user_cache",
         "commands": ["<analysis>"], "purpose": "the wrapper"},
    ]},
    "hypergumbo_lang_demo.loader": {"sites": [
        {"function": "load", "primitive": "importlib.import_module[dynamic]", "family": "dynamic_import",
         "zone": "in_process", "commands": ["<analysis>"], "purpose": "a grammar"},
    ]},
    "hypergumbo_tracker.sync": {"sites": [
        {"function": "push", "primitive": "subprocess.run", "family": "process", "purpose": "left out"},
    ]},
}}

SITES = [
    "hypergumbo-core\thypergumbo_core.fetch:40\tsave\tfs_write\t*.write_bytes",
    "hypergumbo-core\thypergumbo_core.fetch:12\tget\tnetwork\turllib.request.urlopen",
    "hypergumbo-core\thypergumbo_core.fetch:38\tsave\tfs_write\t*.write_bytes",
    "hypergumbo-core\thypergumbo_core.safety_zones:90\tcache_write\tfs_write\t*.write_text",
    "hypergumbo-lang-demo\thypergumbo_lang_demo.loader:7\tload\tdynamic_import\timportlib.import_module[dynamic]",
    "hypergumbo-tracker\thypergumbo_tracker.sync:5\tpush\tprocess\tsubprocess.run",
]


def _build(tmp_path: Path, allowlist: dict, sites: list, capsys) -> tuple[int, str, str]:
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "hypergumbo.io-allowlist.yaml").write_text(yaml.safe_dump(allowlist))
    listing = tmp_path / "sites.tsv"
    listing.write_text("\n".join(sites) + "\n")
    code = sheet.main([str(listing), "--root", str(root)])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _rows(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("| ") and line[2].isdigit()]


def test_rows_are_numbered_in_reading_order_with_their_claims(tmp_path: Path, capsys) -> None:
    code, out, _ = _build(tmp_path, ALLOWLIST, SITES, capsys)
    assert code == 0
    assert _rows(out) == [
        "| 1 | `fetch:12` | `get` | `urllib.request.urlopen` | install | example.invalid \\| pinned"
        " | install-x; add-extras | download the archive |  |",
        "| 2 | `safety_zones:90` | `cache_write` | `*.write_text` | user_cache |  | <analysis> | the wrapper |  |",
        "| 3 | `fetch:38,40` | `save` | `*.write_bytes` | install |  | install-x; add-extras | write it |  |",
        "| 4 | `hypergumbo_lang_demo.loader:7` | `load` | `importlib.import_module[dynamic]` | in_process |  "
        "| <analysis> | a grammar |  |",
    ], "network first; in fs_write the safety_zones wrapper before the module it serves; lines joined and sorted"
    assert "4 entries covering 5 call lines" in out and "sites.tsv" in out
    assert "## process (0 entries)" in out and "## env_write (0 entries)" in out
    assert "push" not in out, "the tracker's entries are left out, as the README's review leaves them out"


def test_the_same_source_gives_the_same_sheet(tmp_path: Path, capsys) -> None:
    first = _build(tmp_path, ALLOWLIST, SITES, capsys)
    again = _build(tmp_path, ALLOWLIST, list(reversed(SITES)), capsys)
    assert first == again


@pytest.mark.parametrize("sites, allowlist_change, says", [
    (SITES[1:], None, "the allowlist counts 2, sites.tsv lists [38]"),
    (SITES + ["hypergumbo-core\thypergumbo_core.fetch:60\tother\tnetwork\tsocket.socket"], None,
     "lines no entry covers: [('hypergumbo_core.fetch', 'other', 'network', 'socket.socket')]"),
    (SITES[:4] + [SITES[4].replace("dynamic_import", "telepathy")], "telepathy",
     "the allowlist counts 1, sites.tsv lists [7]"),
])
def test_an_allowlist_and_scan_that_disagree_are_refused(tmp_path: Path, capsys, sites, allowlist_change, says) -> None:
    allowlist = yaml.safe_load(yaml.safe_dump(ALLOWLIST))
    if allowlist_change:
        allowlist["modules"]["hypergumbo_lang_demo.loader"]["sites"][0]["family"] = allowlist_change
    code, out, err = _build(tmp_path, allowlist, sites, capsys)
    assert (code, out) == (1, "")
    assert says in err
