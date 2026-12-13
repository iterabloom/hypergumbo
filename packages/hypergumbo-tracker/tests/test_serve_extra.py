# SPDX-License-Identifier: MPL-2.0
"""The web server is the ``serve`` extra, not part of the base install.

``pip install hypergumbo-tracker`` brings no web-server dependency; every
module but the server's own imports without them, and ``htrac serve`` without
them prints the install command and exits 1.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import hypergumbo_tracker
from hypergumbo_tracker.cli import EXIT_USER_ERROR, SERVE_DEPENDENCIES, main

_PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
#: The modules that need the extra: the server, and its bcrypt password check.
_SERVER_MODULES = {"serve", "serve_password"}


def _requirement_names(block: str) -> set[str]:
    """Distribution names in one TOML array of requirement strings."""
    return {
        re.split(r"[<>=~!\[; ]", m.group(1))[0].lower()
        for m in re.finditer(r'^\s*"([^"]+)"', block, re.MULTILINE)
    }


def _array(name: str) -> str:
    text = _PYPROJECT.read_text(encoding="utf-8")
    match = re.search(rf"^{name} = \[(.*?)^\]", text, re.MULTILINE | re.DOTALL)
    assert match, name
    return match.group(1)


def test_the_serve_extra_is_the_code_s_list() -> None:
    assert _requirement_names(_array("serve")) == set(SERVE_DEPENDENCIES)


def test_the_base_install_has_no_web_server_dependency() -> None:
    base = _requirement_names(_array("dependencies"))
    assert base  # the parse found the list
    assert not base & {*SERVE_DEPENDENCIES, "httpx"}


def test_every_other_module_imports_without_the_extra() -> None:
    """A fresh interpreter with the serve modules made unimportable."""
    src = str(Path(hypergumbo_tracker.__file__).resolve().parents[1])
    script = f"""
import importlib, json, pkgutil, sys
for name in {list(SERVE_DEPENDENCIES)!r}:
    sys.modules[name] = None
import hypergumbo_tracker
ok, failed = [], {{}}
for info in pkgutil.iter_modules(hypergumbo_tracker.__path__):
    try:
        importlib.import_module("hypergumbo_tracker." + info.name)
        ok.append(info.name)
    except ImportError as exc:
        failed[info.name] = str(exc)
print(json.dumps({{"ok": ok, "failed": failed}}))
"""
    env = {**os.environ, "PYTHONPATH": src + os.pathsep + os.environ.get("PYTHONPATH", "")}
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, env=env,
        check=True,
    )
    result = json.loads(proc.stdout)
    assert set(result["failed"]) == _SERVER_MODULES, result["failed"]
    assert {"cli", "store", "sync", "setup", "tui", "models"} <= set(result["ok"])


@pytest.fixture()
def tracker_root(tmp_path: Path) -> Path:
    root = tmp_path / ".agent"
    for sub in ("tracker/.ops", "tracker-workspace/.ops", "tracker-workspace/stealth"):
        (root / sub).mkdir(parents=True)
    return root


@pytest.mark.parametrize("flags", [[], ["--status"], ["--stop"]])
def test_serve_without_the_extra_names_the_install_command(
    flags: list[str], tracker_root: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setitem(sys.modules, "uvicorn", None)
    with pytest.raises(SystemExit) as exc:
        main(["--tracker-root", str(tracker_root), "serve", *flags])
    assert exc.value.code == EXIT_USER_ERROR
    err = capsys.readouterr().err
    assert "pip install 'hypergumbo-tracker[serve]'" in err
    assert "missing: uvicorn)" in err
