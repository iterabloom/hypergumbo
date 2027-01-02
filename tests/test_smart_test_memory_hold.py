# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/smart-test`` writes down what its tests will take (WI-dulon).

The real shell function is run alone, and asked for the entry it wrote."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import List

import pytest

SMART_TEST = Path(__file__).parent.parent / "scripts" / "smart-test"
NAME = "hold_memory_for_the_tests"


def _held_mb(tmp_path: Path, args: str) -> List[int]:
    lines = SMART_TEST.read_text().splitlines()
    start = lines.index(f"{NAME}() {{")
    function = "\n".join(lines[start:lines.index("}", start) + 1])
    (tmp_path / "bin").mkdir(exist_ok=True)
    nproc = tmp_path / "bin" / "nproc"
    nproc.write_text("#!/bin/sh\necho 6\n")
    nproc.chmod(0o755)
    state = tmp_path / "state" / "hypergumbo" / "runs.json"
    state.unlink(missing_ok=True)
    proc = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", f"{function}\n{NAME} {args}\ncat {state}"],
        env={**os.environ, "XDG_STATE_HOME": str(tmp_path / "state"),
             "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"},
        capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    runs = json.loads(proc.stdout)["runs"]
    assert all(one["what"].startswith("a test run in ") for one in runs)
    return [one["after_mb"] for one in runs]


@pytest.mark.parametrize(("args", "expected_mb"), [
    ("packages/a/tests tests -n auto", 6 * 1750),
    ("packages/a/tests tests -n 2 -q", 2 * 1750),
    ("tests/test_a.py tests/test_b.py -n auto", 2 * 1750),
    ("tests/test_a.py", 1750),
])
def test_it_holds_what_its_workers_will_take(tmp_path: Path, args: str, expected_mb: int) -> None:
    assert _held_mb(tmp_path, args) == [expected_mb]


def test_without_hypergumbo_installed_the_tests_run_all_the_same(tmp_path: Path) -> None:
    lines = SMART_TEST.read_text().splitlines()
    start = lines.index(f"{NAME}() {{")
    function = "\n".join(lines[start:lines.index("}", start) + 1])
    (tmp_path / "python3").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "python3").chmod(0o755)
    proc = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", f"{function}\n{NAME} tests -n auto\necho went on"],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True, text=True, timeout=60)
    assert (proc.returncode, proc.stdout) == (0, "went on\n")
