# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/compare-surveys``: its exit codes, and one real pair of surveys.

The three levels are tested beside ``hypergumbo_core.survey_comparison``. Here
the command is: agreement exits 0, a difference 1, and a run that could not
compare anything 2, so a failure never reads as agreement. The last test
surveys a small tree twice with different thread counts.

The script imports hypergumbo_core and runs it, so these tests are here, where it is
installed, and not in the top-level ``tests/``: the scheduled run of those has no
hypergumbo package, on purpose (``tests/helpers_package_src.py``).
"""
# covers: scripts/compare-surveys
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "compare-surveys"


def _script() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("compare_surveys", str(SCRIPT))
    spec = importlib.util.spec_from_loader("compare_surveys", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _write(path: Path, edges: list[dict[str, object]]) -> str:
    nodes = [{"id": "a", "path": "a.py"}, {"id": "b", "path": "b.py"}]
    path.write_text(json.dumps({"nodes": nodes, "edges": edges}), encoding="utf-8")
    return str(path)


def test_equal_surveys_exit_0_and_a_lost_edge_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    script = _script()
    edge: dict[str, object] = {"src": "a", "dst": "b", "type": "calls"}
    whole, same = _write(tmp_path / "w", [edge]), _write(tmp_path / "s", [edge])
    lost, report = _write(tmp_path / "l", []), tmp_path / "report.json"
    assert script.main(["compare", same, whole]) == 0
    assert "L0 equal; L1 equal; L2 equal" in capsys.readouterr().out
    assert script.main(["--report", str(report), "compare", lost, whole]) == 1
    out = capsys.readouterr().out
    assert "edges -1/+0" in out and "1/2 seeds differ (1 miss a file)" in out
    assert json.loads(report.read_text())["equal"] is False


def test_nothing_compared_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    script = _script()
    good = _write(tmp_path / "g", [])
    (tmp_path / "bad").write_text("not json", encoding="utf-8")
    assert script.main(["compare", str(tmp_path / "absent"), good]) == 2
    assert script.main(["compare", str(tmp_path / "bad"), good]) == 2
    assert script.main(["--max-seeds", "0", "compare", good, good]) == 2
    assert script.main(["full", "--repo", str(tmp_path), "--runs", "1"]) == 2
    assert script.main(["full", "--repo", str(tmp_path), "--threads", "two"]) == 2
    assert script.main(["full", "--repo", str(tmp_path / "absent"),
                        "--work", str(tmp_path / "work")]) == 2
    assert "failed (exit" in capsys.readouterr().err


def test_two_real_surveys_with_different_thread_counts_agree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "shop"
    repo.mkdir()
    (repo / "price.py").write_text("def total(n):\n    return n * 2\n", encoding="utf-8")
    (repo / "cart.py").write_text(
        "from price import total\n\n\ndef checkout(n):\n    return total(n)\n", encoding="utf-8")
    code = _script().main(["full", "--repo", str(repo), "--threads", "1,4",
                           "--work", str(tmp_path / "work")])
    out, err = capsys.readouterr()
    assert code == 0, out + err
    assert "L0 equal; L1 equal; L2 equal" in out
