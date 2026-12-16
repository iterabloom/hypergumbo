# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/write-site-reports``: one show-site-reach report per row of the reading sheet.

The script's own work is finding each row's slice and naming its report; what a
report says is show-site-reach's. So the repository here has a stand-in
show-site-reach that prints its arguments, and the tests read those back.
"""

# covers: scripts/write-site-reports
from __future__ import annotations

import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load():
    loader = importlib.machinery.SourceFileLoader("write_site_reports", str(SCRIPTS / "write-site-reports"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("write_site_reports", loader))
    loader.exec_module(module)
    return module


reports = _load()

STAND_IN = """\
import sys
print("args:", " ".join(sys.argv[1:]))
if sys.argv[1].startswith("broken"):
    print("it broke", file=sys.stderr)
    sys.exit(3)
if sys.argv[1].startswith("gitleaks"):
    print("  NOT IN THE SLICE: X")
"""

SHEET = """\
# Reading sheet

## network (1 entries)

| # | site | function | primitive | zone | target / program | reaching commands | recorded purpose | verdict |
|---|---|---|---|---|---|---|---|---|
| 1 | `gitleaks:257` | `install_gitleaks` | `urllib.request.urlopen` | install | x | y | z |  |

## fs_write (2 entries)

| # | site | function | primitive | zone | target / program | reaching commands | recorded purpose | verdict |
|---|---|---|---|---|---|---|---|---|
| 2 | `safety_zones:535,551` | `cache_rmtree` | `shutil.rmtree` | user_cache | x | y | z |  |
| 3 | `hypergumbo_lang_demo.loader:7` | `load` | `*.write_text` | in_process | x | y | z |  |
"""

INDEX = """\
hypergumbo_core.gitleaks\t234\t337\thypergumbo_core.gitleaks__install_gitleaks.slice.json
hypergumbo_core.safety_zones\t530\t560\thypergumbo_core.safety_zones__cache_rmtree.slice.json
hypergumbo_lang_demo.loader\t5\t9\thypergumbo_lang_demo.loader__load.slice.json
"""


@pytest.fixture()
def setup(tmp_path: Path) -> dict:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "scripts" / "show-site-reach").write_text(STAND_IN)
    slices = tmp_path / "slices"
    slices.mkdir()
    (slices / "index.tsv").write_text(INDEX)
    paths = {"root": root, "slices": slices, "shared": tmp_path / "shared.tsv", "out": tmp_path / "reports",
             "sheet": tmp_path / "READING_SHEET.md"}
    paths["sheet"].write_text(SHEET)
    return paths


def _run(paths: dict) -> int:
    return reports.main([str(paths["sheet"]), str(paths["slices"]), str(paths["shared"]), str(paths["out"]),
                         "--root", str(paths["root"])])


def test_each_row_gets_show_site_reach_on_the_slice_that_holds_its_first_line(setup, capsys) -> None:
    assert _run(setup) == 0
    written = sorted(p.name for p in setup["out"].iterdir())
    assert written == ["001_gitleaks_257.txt", "002_safety_zones_535-551.txt", "003_hypergumbo_lang_demo.loader_7.txt"]
    second = (setup["out"] / "002_safety_zones_535-551.txt").read_text()
    slice_file = setup["slices"] / "hypergumbo_core.safety_zones__cache_rmtree.slice.json"
    assert second == f"args: safety_zones:535,551 --slice {slice_file} --shared {setup['shared']} --whole\n"
    third = (setup["out"] / "003_hypergumbo_lang_demo.loader_7.txt").read_text()
    assert "hypergumbo_lang_demo.loader__load.slice.json" in third, "a module outside core is written whole"
    out = capsys.readouterr().out
    assert "  1 gitleaks:257" in out and "1 cross-check misses" in out
    assert "write-site-reports: 3 reports in" in out and ", 0 failed" in out


def test_a_row_with_no_slice_or_a_failed_report_is_still_written_and_fails_the_run(setup, capsys) -> None:
    setup["sheet"].write_text(SHEET.replace("`gitleaks:257`", "`gitleaks:900`").replace("`hypergumbo_lang_demo.loader:7`",
                                                                                          "`broken:7`"))
    (setup["slices"] / "index.tsv").write_text(INDEX + "hypergumbo_core.broken\t1\t9\tb.slice.json\n")
    assert _run(setup) == 1
    assert (setup["out"] / "001_gitleaks_900.txt").read_text() == f"[no slice in {setup['slices']} holds gitleaks:900]\n"
    broken = (setup["out"] / "003_broken_7.txt").read_text()
    assert broken.endswith("\n[stderr]\nit broke\n")
    assert (setup["out"] / "002_safety_zones_535-551.txt").is_file(), "the good row is written too"
    assert ", 2 failed" in capsys.readouterr().out
