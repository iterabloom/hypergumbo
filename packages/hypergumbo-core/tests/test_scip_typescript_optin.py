# SPDX-License-Identifier: AGPL-3.0-or-later
"""What ``install-backend`` tells a person who installs scip-typescript by hand.

How the backend is switched is every backend's: ``test_type_backends``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from hypergumbo_core.install_steps import (
    SCIP_TYPESCRIPT_REFERENCE,
    scip_python_install_steps,
    scip_typescript_install_steps,
)

HOME = Path("/home/u")
LOCAL_BIN_ON_PATH = {"PATH": "/usr/bin:/home/u/.local/bin"}


def _which(*present: str):
    def which(name: str) -> Optional[str]:
        return f"/usr/bin/{name}" if name in present else None
    return which


class TestTheInstallSteps:
    def test_with_npm_present_the_steps_are_the_install_and_the_check(self) -> None:
        text = scip_typescript_install_steps(
            which=_which("npm"), environ=LOCAL_BIN_ON_PATH, home=HOME, platform="linux")
        commands = [line.strip() for line in text.splitlines() if line.startswith("  ")]
        assert commands == [
            "# scip-typescript, into ~/.local/bin (no root needed):",
            'npm install -g --prefix "$HOME/.local" @sourcegraph/scip-typescript@0.4.0',
            "# check: this prints 0.4.0",
            "scip-typescript --version",
        ]
        assert text.startswith("scip-typescript 0.4.0 is not installed, or not on PATH.")
        assert f"Reference: {SCIP_TYPESCRIPT_REFERENCE}" in text

    def test_without_npm_node_comes_first(self) -> None:
        text = scip_typescript_install_steps(
            which=_which(), environ=LOCAL_BIN_ON_PATH, home=HOME, platform="linux")
        assert text.index("nvm install --lts") < text.index("@sourcegraph/scip-typescript@0.4.0")

    def test_a_broken_binary_names_the_node_it_needs(self) -> None:
        text = scip_typescript_install_steps(
            which=_which("npm", "scip-typescript"), environ=LOCAL_BIN_ON_PATH, home=HOME,
            platform="linux")
        assert text.startswith(
            "/usr/bin/scip-typescript was found, but `scip-typescript --version` failed. "
            "It runs on Node.js 18 or newer")

    def test_each_indexer_names_its_own_package_and_node(self) -> None:
        python = scip_python_install_steps(
            which=_which("npm", "scip-python"), environ=LOCAL_BIN_ON_PATH, home=HOME,
            platform="linux")
        assert "Node.js 16 or newer" in python and "scip-typescript" not in python
        assert "@sourcegraph/scip-python@0.6.6" in python

    def test_the_defaults_read_this_machine(self) -> None:
        assert "scip-typescript --version" in scip_typescript_install_steps()
