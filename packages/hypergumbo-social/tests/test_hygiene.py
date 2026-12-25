# SPDX-License-Identifier: AGPL-3.0-or-later
"""Packaging hygiene: core stays Tor-free, imports do nothing, no onion constants."""

from __future__ import annotations

import re
import subprocess
import sys
import zipfile
from pathlib import Path

import hypergumbo_core
import pytest

PKG = Path(__file__).resolve().parents[1]
SRC = PKG / "src" / "hypergumbo_social"
CORE_SRC = Path(hypergumbo_core.__file__).parent
ONION = re.compile(rb"[a-z2-7]{16,56}\.onion")


def test_core_never_names_this_package():
    hits = [p for p in CORE_SRC.rglob("*.py")
            if "hypergumbo_social" in p.read_text(encoding="utf-8", errors="replace")]
    assert hits == []


def test_importing_every_module_does_no_io():
    """Run in a fresh interpreter with socket, subprocess and file writes trapped."""
    modules = sorted(
        "hypergumbo_social." + ".".join(p.relative_to(SRC).with_suffix("").parts)
        for p in SRC.rglob("*.py") if p.name != "__init__.py") + ["hypergumbo_social"]
    probe = (
        "import builtins, socket, subprocess, os\n"
        "def trap(*a, **k): raise SystemExit('I/O at import: %r' % (a[:1],))\n"
        "socket.socket.connect = trap; subprocess.Popen.__init__ = trap\n"
        "real_open = builtins.open\n"
        "def guarded(f, mode='r', *a, **k):\n"
        "    if any(c in mode for c in 'wax+'): trap(f)\n"
        "    return real_open(f, mode, *a, **k)\n"
        "builtins.open = guarded\n"
        f"import importlib\nfor m in {modules!r}: importlib.import_module(m)\n"
        "print('clean')\n")
    done = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                          timeout=120)
    assert done.stdout.strip() == "clean", done.stderr


def test_no_onion_address_in_the_source_tree():
    hits = [p for p in SRC.rglob("*") if p.is_file() and ONION.search(p.read_bytes())]
    assert hits == []


def test_built_wheel_contains_no_onion_address(tmp_path):
    done = subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-build-isolation",
         "-q", "-w", str(tmp_path), str(PKG)], capture_output=True, text=True, timeout=300)
    if done.returncode != 0:
        pytest.fail(done.stderr)
    (wheel,) = tmp_path.glob("hypergumbo_social-*.whl")
    with zipfile.ZipFile(wheel) as zf:
        names = zf.namelist()
        assert any(n.endswith("relay/server.py") for n in names)
        assert not [n for n in names if ONION.search(zf.read(n))]
