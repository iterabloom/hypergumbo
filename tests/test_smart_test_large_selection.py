# SPDX-License-Identifier: AGPL-3.0-or-later
"""A selection of thousands of test files does not stop ``smart-test``.

Linux takes at most 128 KiB in ONE argument of a command (``MAX_ARG_STRLEN``),
whatever the total may be. A list of test files interpolated into a
``python3 -c`` program is one argument, so past about 2,100 files that program
cannot be started (exit 126), and under ``set -e`` the run ends before pytest.
The wall-time estimate therefore reads the list from standard input.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "smart-test"


def test_the_time_estimate_takes_a_selection_larger_than_one_argument(tmp_path: Path) -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    block = re.search(r'^ETA=\$\(python3.*?^fi$', text, re.M | re.S)
    assert block is not None
    names = [f"packages/some-package/tests/test_{'x' * 40}_{i}.py" for i in range(3000)]
    assert len("\n".join(names)) > 128 * 1024
    timings = tmp_path / "hypergumbo_lab_notebook" / "test_timings.json"
    timings.parent.mkdir()
    timings.write_text(json.dumps({
        f"{names[-1]}::test_a": {"runs": [{"seconds": 600.0 * (os.cpu_count() or 1)}]},
    }))
    (tmp_path / "names.txt").write_text("\n".join(names))
    done = subprocess.run(
        ["bash", "-c", f'set -euo pipefail\nREPO_ROOT={SCRIPT.parent.parent}\nAFFECTED_TESTS=$(cat "$HOME/names.txt")\n{block.group(0)}\necho reached'],
        env={**os.environ, "HOME": str(tmp_path)}, capture_output=True, text=True, check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
    assert "estimated wall time: ~10m" in done.stdout and "reached" in done.stdout


def test_no_embedded_program_interpolates_the_selection() -> None:
    assert "'''$AFFECTED_TESTS'''" not in SCRIPT.read_text(encoding="utf-8")
