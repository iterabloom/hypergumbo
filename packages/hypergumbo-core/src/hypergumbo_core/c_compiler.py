# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether this machine has a C compiler, and how its user would install one.

Rust build scripts are linked with one and the source-built grammars are
compiled with one. Installing it changes the whole system and, on most Linux
machines, needs the administrator's password, so hypergumbo never does it: it
shows the one command that fits this machine and leaves it to the user.

A machine this module does not know gets no command. A wrong one is worse than
"install a C compiler".
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Callable, Optional

_COMPILERS = ("cc", "gcc", "clang")
REFERENCE = "https://gcc.gnu.org/install/binaries.html"

#: ``ID`` or ``ID_LIKE`` of ``/etc/os-release`` -> the install command.
_LINUX_COMMANDS = {
    "debian": "apt-get install build-essential",
    "ubuntu": "apt-get install build-essential",
    "fedora": "dnf install gcc",
    "rhel": "dnf install gcc",
    "arch": "pacman -S gcc",
    "suse": "zypper install gcc",
    "opensuse": "zypper install gcc",
    "alpine": "apk add build-base",
}


def has_c_compiler(which: Optional[Callable[[str], Optional[str]]] = None) -> bool:
    look = shutil.which if which is None else which
    return any(look(name) for name in _COMPILERS)


def _linux_family(os_release: Path) -> "list[str]":
    """The system's ``ID``, then what ``ID_LIKE`` says it is like."""
    try:
        lines = os_release.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    fields = dict(line.split("=", 1) for line in lines if "=" in line)
    return " ".join(fields.get(key, "").strip("\"'") for key in ("ID", "ID_LIKE")).split()


def install_command(
    *, platform: Optional[str] = None, os_release: Path = Path("/etc/os-release"), root: Optional[bool] = None,
) -> Optional[str]:
    """The command that installs a C compiler here, or None when it is not known."""
    system = sys.platform if platform is None else platform
    if system == "darwin":
        return "xcode-select --install"
    if not system.startswith("linux"):
        return None
    command = next((_LINUX_COMMANDS[name] for name in _linux_family(os_release) if name in _LINUX_COMMANDS), None)
    if command is None:
        return None
    is_root = os.geteuid() == 0 if root is None else root
    return command if is_root else f"sudo {command}"


def advice(command: Optional[str]) -> str:
    """What to tell the user: the command in a terminal of their own, or a pointer."""
    if command is None:
        return f"Install a C compiler: {REFERENCE}"
    password = ", and it needs your password" if command.startswith("sudo ") else ""
    return (
        f"Installing one changes your whole system{password}, so hypergumbo won't do it for you.\n"
        f"If you want it, run this yourself in another terminal:\n\n  {command}"
    )
