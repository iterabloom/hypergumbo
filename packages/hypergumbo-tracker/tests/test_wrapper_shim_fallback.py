# SPDX-License-Identifier: MPL-2.0
"""The ``scripts/tracker`` shim ``htrac setup`` writes never runs a module of
the directory it is typed in.

With no ``hypergumbo-tracker`` on PATH the shim falls back to ``python3``.
Plain ``python3 -c``/``-m`` put the working directory first on ``sys.path``,
so a ``hypergumbo_tracker`` package in the repository would run in place of
the installed one. The fallback runs isolated (``-I``). The recovery hooks
avoid ``-m`` altogether: ``test_recovery_hooks.py``.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from hypergumbo_tracker.setup import _TRACKER_SHIM


def test_the_module_fallback_never_imports_from_the_working_directory(
    tmp_path: Path,
) -> None:
    shim = tmp_path / "tracker"
    shim.write_text(_TRACKER_SHIM)
    shim.chmod(0o755)
    repo = tmp_path / "repo"
    marker = tmp_path / "planted-ran"
    planted = repo / "hypergumbo_tracker"
    planted.mkdir(parents=True)
    for name in ("__init__.py", "cli.py"):
        (planted / name).write_text(f"open({str(marker)!r}, 'w').close()\n")
    env = {**os.environ, "PATH": "/usr/bin:/bin"}
    env.pop("PYTHONPATH", None)
    subprocess.run(
        ["bash", str(shim), "--help"],  # noqa: S607
        cwd=repo, env=env, capture_output=True, text=True, check=False,
    )
    assert not marker.exists()
    assert "python3 -I -m hypergumbo_tracker.cli" in _TRACKER_SHIM
