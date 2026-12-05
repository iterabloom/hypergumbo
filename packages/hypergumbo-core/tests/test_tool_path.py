# SPDX-License-Identifier: AGPL-3.0-or-later
"""``tool_path``: an external tool found on ``PATH`` is never the repository's.

The functions take ``environ`` and ``which`` so no test reads the real
``PATH``; the one that resolves symlinks works on real files under
``tmp_path``.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/tool_path.py
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

from hypergumbo_core.tool_path import outside_environment, outside_path, resolve_outside


def _path(*entries: str) -> dict[str, str]:
    return {"PATH": os.pathsep.join(entries), "NODE_OPTIONS": "--max-old-space-size=99"}


class TestOutsidePath:
    def test_relative_empty_and_inside_entries_go_and_the_order_stays(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        (repo / "node_modules" / ".bin").mkdir(parents=True)
        environ = _path("/opt/b", ".", "", "node_modules/.bin",
                        str(repo / "node_modules" / ".bin"), str(repo), "/opt/a")
        assert outside_path(repo, environ) == os.pathsep.join(["/opt/b", "/opt/a"])

    def test_a_link_from_outside_into_the_repository_is_inside(self, tmp_path: Path) -> None:
        repo, link = tmp_path / "repo", tmp_path / "link"
        (repo / "bin").mkdir(parents=True)
        link.symlink_to(repo / "bin")
        assert outside_path(repo, _path(str(link), "/opt/a")) == "/opt/a"

    def test_without_a_repository_only_relative_entries_go(self) -> None:
        assert outside_path(None, _path(".", "/opt/a", "x/bin")) == "/opt/a"
        assert outside_path(None, {}) == ""

    def test_the_environment_keeps_everything_but_path(self, tmp_path: Path) -> None:
        child = outside_environment(tmp_path, _path(".", "/opt/a"))
        assert child == {"PATH": "/opt/a", "NODE_OPTIONS": "--max-old-space-size=99"}


class TestResolveOutside:
    def test_which_is_asked_over_the_outside_path_only(self, tmp_path: Path) -> None:
        asked: list[str] = []

        def which(name: str, path: str = "") -> Optional[str]:
            asked.append(path)
            return f"/opt/a/{name}"

        assert resolve_outside("tool", tmp_path, _path(".", "/opt/a"), which=which) == (
            "/opt/a/tool", None)
        assert asked == ["/opt/a"]

    def test_not_found(self, tmp_path: Path) -> None:
        assert resolve_outside("tool", tmp_path, _path("/opt/a"),
                               which=lambda name, **_: None) == (None, None)

    def test_a_relative_answer_is_refused(self, tmp_path: Path) -> None:
        found, why = resolve_outside("tool", tmp_path, _path("/opt/a"),
                                     which=lambda name, **_: "bin/tool")
        assert found is None and why is not None and "relative path" in why

    def test_a_link_into_the_repository_is_refused(self, tmp_path: Path) -> None:
        repo, outside = tmp_path / "repo", tmp_path / "bin"
        repo.mkdir()
        outside.mkdir()
        (repo / "tool").write_text("#!/bin/sh\n")
        (repo / "tool").chmod(0o755)
        (outside / "tool").symlink_to(repo / "tool")
        found, why = resolve_outside("tool", repo, _path(str(outside)))
        assert found is None and why is not None and "inside the analysed repository" in why

    def test_the_real_which_finds_a_tool_outside(self, tmp_path: Path) -> None:
        """Control: the default ``which`` and a real executable outside."""
        repo, outside = tmp_path / "repo", tmp_path / "bin"
        repo.mkdir()
        outside.mkdir()
        tool = outside / "tool"
        tool.write_text("#!/bin/sh\n")
        tool.chmod(0o755)
        assert resolve_outside("tool", repo, _path(str(outside))) == (str(tool), None)
        assert resolve_outside("tool", None, _path(str(outside))) == (str(tool), None)
