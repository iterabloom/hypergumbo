# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one command that installs a C compiler on this machine, or none."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.c_compiler import advice, has_c_compiler, install_command


@pytest.mark.parametrize("release, command", [
    ("ID=ubuntu\nID_LIKE=debian\n", "sudo apt-get install build-essential"),
    ('NAME="Linux Mint"\nID=linuxmint\nID_LIKE="ubuntu debian"\n', "sudo apt-get install build-essential"),
    ('ID="rocky"\nID_LIKE="rhel centos fedora"\n', "sudo dnf install gcc"),
    ("ID=arch\n", "sudo pacman -S gcc"),
    ('ID="opensuse-leap"\nID_LIKE="suse opensuse"\n', "sudo zypper install gcc"),
    ("ID=alpine\n", "sudo apk add build-base"),
    ("ID=nixos\n\n", None),
])
def test_each_linux_gets_its_own_command(tmp_path: Path, release: str, command: "str | None") -> None:
    path = tmp_path / "os-release"
    path.write_text(release)
    assert install_command(platform="linux", os_release=path, root=False) == command
    as_root = install_command(platform="linux", os_release=path, root=True)
    assert as_root == (command and command.removeprefix("sudo "))


def test_other_systems(tmp_path: Path) -> None:
    assert install_command(platform="darwin") == "xcode-select --install"
    assert install_command(platform="win32") is None
    assert install_command(platform="linux", os_release=tmp_path / "absent") is None
    assert install_command() is None or isinstance(install_command(), str)


def test_the_advice_mentions_a_password_only_when_one_is_needed() -> None:
    assert "needs your password" in advice("sudo dnf install gcc") and "  sudo dnf install gcc" in advice("sudo dnf install gcc")
    assert "password" not in advice("apt-get install build-essential")
    assert advice(None).startswith("Install a C compiler: https://")


def test_any_of_the_usual_names_counts() -> None:
    assert has_c_compiler(lambda name: "/usr/bin/clang" if name == "clang" else None)
    assert not has_c_compiler(lambda _name: None)
    assert isinstance(has_c_compiler(), bool)
