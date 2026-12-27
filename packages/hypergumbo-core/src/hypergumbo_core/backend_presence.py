# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether a type-checker backend is installed: the question, kept apart from the answer "install it".

A backend has two halves, a hypergumbo package and a program, and is installed
when both are here: the package imports, the program answers ``--version``.
Every analysis command asks this, and analysis never downloads anything. So
nothing in this module calls an installer: the installer is
``backend_install``, which asks here and is reached from the install commands
alone. Kept in one table with the installers, the question would make every
command a caller of a download, to a reader and to the checks that read the
call graph (``check-allowlist-commands``, the ``runtime-cli-no-network`` claim).
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional


def has_package(name: str) -> bool:
    """Whether the hypergumbo package of the backend ``name`` can be imported."""
    from . import (
        rust_analyzer_install, scip_go_install, scip_java_install, scip_python_install, scip_typescript_install,
    )

    return {
        "scip-python": scip_python_install.is_scip_python_integration_installed,
        "scip-typescript": scip_typescript_install.is_scip_typescript_integration_installed,
        "scip-go": scip_go_install.is_scip_go_integration_installed,
        "scip-java": scip_java_install.is_scip_java_integration_installed,
        "rust-analyzer": rust_analyzer_install.is_rust_analyzer_integration_installed,
    }[name]()


def has_program(name: str, *, repo_root: Optional[Path] = None) -> bool:
    """Whether the backend's program answers, found outside ``repo_root``."""
    from . import (
        rust_analyzer_install, scip_go_install, scip_java_install, scip_python_install, scip_typescript_install,
    )

    return {
        "scip-python": scip_python_install.is_scip_python_available,
        "scip-typescript": scip_typescript_install.is_scip_typescript_available,
        "scip-go": scip_go_install.is_scip_go_available,
        "scip-java": scip_java_install.is_scip_java_available,
        "rust-analyzer": rust_analyzer_install.is_rust_analyzer_available,
    }[name](repo_root=repo_root)


def is_backend_installed(name: str, *, repo_root: Optional[Path] = None) -> bool:
    """Whether both halves are here, the program outside ``repo_root``."""
    return has_package(name) and has_program(name, repo_root=repo_root)
