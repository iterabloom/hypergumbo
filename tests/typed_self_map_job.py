# SPDX-License-Identifier: AGPL-3.0-or-later
"""The typed self-map as a runner's job: ``scripts/typed-self-map``, started by pytest.

NOT COLLECTED BY A TEST RUN: its name is not a test file's. It runs when it is named, and
``scripts/typed-self-map-remote`` names it, as the one file of a test job. A runner takes
test files and nothing else, so the self-map goes there as one: in the container, with no
network, that any test of the commit runs in.

The map needs scip-python and Node.js, which that container lacks. The job's commit
carries them in :data:`BOX`, packed by the machine that sent it, and this file takes them
out of the tree before the map is made, so that they are no part of it.

WHAT IT REPORTS, as properties of its junit entry (pytest shows no output of a test that
passed): the script's exit status and verdict, and the end of each of its logs. It passes
when the script does. What the verdict is worth is decided by the sender.
"""
from __future__ import annotations

import os
import subprocess
import tarfile
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent.parent
BOX = ".hg-self-map-tools"
LOG_CHARACTERS = 200_000
#: What a test run puts in the environment for its own processes. The build is no test:
#: measured for coverage it would take several times as long.
OF_THE_TEST_RUN = ("COV_", "COVERAGE_", "PYTEST_", "SMART_TEST_")


def test_typed_self_map(tmp_path: Path, record_property: Callable[[str, object], None]) -> None:
    box, tools, logs = ROOT / BOX, tmp_path / "tools", tmp_path / "logs"
    with tarfile.open(box / "tools.tar.xz") as packed:
        packed.extractall(tools, filter="data")
    (box / "tools.tar.xz").unlink()
    box.rmdir()
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(OF_THE_TEST_RUN) and k != "PYTHONPATH"}
    env["PATH"] = f"{tools / 'bin'}{os.pathsep}{env['PATH']}"
    done = subprocess.run(["bash", str(ROOT / "scripts" / "typed-self-map"), "--log-dir", str(logs)],
                          env=env, capture_output=True, text=True, check=False)
    lines = done.stdout.strip().splitlines()
    record_property("exit", done.returncode)
    record_property("verdict", lines[-1] if lines else "")
    record_property("log:stderr.log", done.stderr[-LOG_CHARACTERS:])
    for log in sorted(logs.glob("*.log")):
        record_property(f"log:{log.name}",
                        log.read_text(encoding="utf-8", errors="replace")[-LOG_CHARACTERS:])
    assert done.returncode == 0, lines[-1:] or done.stderr[-2000:]
