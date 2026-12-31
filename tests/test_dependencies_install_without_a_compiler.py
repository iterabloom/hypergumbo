# SPDX-License-Identifier: AGPL-3.0-or-later
"""``pip install hypergumbo`` needs no C compiler.

``.ci/wheel-hashes.txt`` names, for every pinned release, its source archive and
the wheels CI's Python can install. A runtime dependency with an archive there
and no wheel is compiled by whoever installs it, so it fails here unless it is
pure Python. Linux x86_64 only: another platform's missing wheel does not show
in that file.
"""
# covers: .ci/wheel-hashes.txt
from __future__ import annotations

import re
import sys
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - 3.10 has no tomllib; pytest brings tomli there
    import tomli as tomllib

REPO_ROOT = Path(__file__).resolve().parent.parent
#: Published as a source archive only, and pure Python: pip builds it anywhere.
PURE_PYTHON = {"proquint"}


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _built_from_source(listed: str) -> set[str]:
    """The releases of a hash list that have a source archive and no wheel."""
    files = re.findall(r"^[0-9a-f]{64}  (.+?)-\d\S*?(\.whl|\.tar\.gz)$", listed, re.MULTILINE)
    wheels = {_normal(name) for name, kind in files if kind == ".whl"}
    return {_normal(name) for name, _kind in files} - wheels


def test_no_runtime_dependency_is_built_from_c_source() -> None:
    built = _built_from_source((REPO_ROOT / ".ci" / "wheel-hashes.txt").read_text(encoding="utf-8"))
    assert built >= PURE_PYTHON, "the listing no longer reads as this test expects"
    needed = {
        _normal(re.match(r"[A-Za-z0-9._-]*[A-Za-z0-9]", line).group())
        for project in (REPO_ROOT / "packages").glob("*/pyproject.toml")
        for line in tomllib.loads(project.read_text(encoding="utf-8"))["project"].get("dependencies", [])
    }
    assert needed >= PURE_PYTHON
    assert not (needed & built) - PURE_PYTHON


def test_a_wheel_beside_the_archive_is_no_build() -> None:
    listed = "".join(f"{'0' * 64}  {name}\n" for name in (
        "tree_sitter_c-0.24.2-cp310-abi3-manylinux2014_x86_64.whl", "tree_sitter_c-0.24.2.tar.gz",
        "tree_sitter_cmake-0.7.2.post1.tar.gz"))
    assert _built_from_source(listed) == {"tree-sitter-cmake"}
