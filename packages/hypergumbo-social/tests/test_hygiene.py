# SPDX-License-Identifier: AGPL-3.0-or-later
"""Packaging hygiene: core stays Tor-free, imports do nothing, no onion constants."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import hypergumbo_core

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


def test_the_wheel_is_configured_to_hold_exactly_the_scanned_tree():
    """The wheel holds ``src/hypergumbo_social`` and nothing else, so the scan
    above reads every byte that ships.

    Read from the build configuration, not from a built wheel: building one
    needs the build backend importable in the test environment, which an
    editable install does not provide (pip builds in an isolated environment),
    so a test that built the wheel passed only where the backend happened to
    be installed. A wheel-content scan belongs with the release build."""
    from hypergumbo_core.profile import _load_toml

    manifest = _load_toml((PKG / "pyproject.toml").read_text(encoding="utf-8"))
    assert manifest["tool"]["hatch"]["build"] == {
        "targets": {"wheel": {"packages": ["src/hypergumbo_social"]}}}
    assert SRC == PKG / "src" / "hypergumbo_social"
    assert (SRC / "relay" / "server.py").is_file()
