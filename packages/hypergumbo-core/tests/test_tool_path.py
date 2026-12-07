# SPDX-License-Identifier: AGPL-3.0-or-later
"""``tool_path``: an external tool found on ``PATH`` is never the repository's.

The functions take ``environ`` and ``which`` so no test reads the real
``PATH``; the one that resolves symlinks works on real files under
``tmp_path``. The declared root's rule (``enclosing_repository``) is tested
on real ``.git`` entries under ``tmp_path``, with ``HOME`` pointed there too.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/tool_path.py
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Optional

import pytest

from hypergumbo_core.tool_path import (
    analysis_root,
    enclosing_repository,
    outside_environment,
    outside_path,
    resolve_outside,
    restore_analysis_root,
    set_analysis_root,
)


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


@pytest.fixture(autouse=True)
def _hermetic_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``HOME`` is the test's own temporary root, so every directory above it
    is "home or above" and never taken as a root: a ``.git`` above pytest's
    temporary directory (a ``--basetemp`` inside a checkout) decides nothing."""
    monkeypatch.setenv("HOME", str(tmp_path))


@pytest.fixture
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """For the tests about home: ``HOME`` one level down, ``tmp_path/home``."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


class TestTheDeclaredRootIsTheEnclosingRepository:
    """``set_analysis_root`` declares the repository holding the named
    directory (``enclosing_repository``): the nearest ``.git`` holder at or
    above it, never the home directory or above from below. ``HOME`` is under
    ``tmp_path`` in every test, so neither the real one nor anything above
    the temporary directory plays a part."""

    def test_a_subdirectory_of_a_repository_declares_the_repository(self, tmp_path: Path) -> None:
        repo = tmp_path / "R"
        (repo / ".git").mkdir(parents=True)
        (repo / "sub" / "deep").mkdir(parents=True)
        assert enclosing_repository(repo / "sub" / "deep") == repo.resolve()
        assert enclosing_repository(repo / "nope") == repo.resolve()  # not there: same rule
        previous = set_analysis_root(repo / "sub")
        try:
            assert analysis_root() == repo.resolve()
        finally:
            restore_analysis_root(previous)

    def test_the_named_directory_holding_git_is_the_root_even_inside_another(
        self, tmp_path: Path,
    ) -> None:
        outer = tmp_path / "R"
        (outer / ".git").mkdir(parents=True)
        (outer / "inner" / ".git").mkdir(parents=True)
        assert enclosing_repository(outer / "inner") == (outer / "inner").resolve()
        assert enclosing_repository(outer) == outer.resolve()

    def test_no_git_anywhere_declares_the_named_directory(self, tmp_path: Path) -> None:
        tree = tmp_path / "plain" / "sub"
        tree.mkdir(parents=True)
        assert enclosing_repository(tree) == tree.resolve()

    def test_a_home_repository_is_not_the_root_of_a_tree_below_it(
        self, tmp_path: Path, _home: Path,
    ) -> None:
        """The dotfiles checkout: ``~/.git`` and a tree under home with no
        ``.git`` of its own. The tree is the root, and ``~/.cargo/bin`` stays."""
        (_home / ".git").mkdir()
        tree = _home / "proj" / "sub"
        tree.mkdir(parents=True)
        (_home / ".cargo" / "bin").mkdir(parents=True)
        assert enclosing_repository(tree) == tree.resolve()
        previous = set_analysis_root(tree)
        try:
            env = _path(str(_home / ".cargo" / "bin"), "/opt/a")
            assert outside_path(tree, env) == env["PATH"]
        finally:
            restore_analysis_root(previous)

    def test_a_tree_under_a_home_repository_with_its_own_git_is_its_own_root(
        self, _home: Path,
    ) -> None:
        (_home / ".git").mkdir()
        (_home / "proj" / ".git").mkdir(parents=True)
        (_home / "proj" / "sub").mkdir()
        assert enclosing_repository(_home / "proj" / "sub") == (_home / "proj").resolve()

    def test_naming_the_home_directory_declares_it(self, tmp_path: Path, _home: Path) -> None:
        """A ``.git`` above home is never taken; one in home is home itself."""
        (tmp_path / ".git").mkdir()
        assert enclosing_repository(_home) == _home.resolve()
        (_home / ".git").mkdir()
        assert enclosing_repository(_home) == _home.resolve()

    def test_a_git_file_counts(self, tmp_path: Path) -> None:
        """A linked work tree or a submodule has a ``.git`` FILE; the nearest
        holder wins, so the submodule is the root, not its superproject."""
        superproject = tmp_path / "S"
        module = superproject / "mod"
        (module / "sub").mkdir(parents=True)
        (module / ".git").write_text("gitdir: ../.git/modules/mod\n")
        assert enclosing_repository(module / "sub") == module.resolve()
        (superproject / ".git").mkdir()
        assert enclosing_repository(module / "sub") == module.resolve()
        assert enclosing_repository(superproject / "bin") == superproject.resolve()

    def test_symlinked_spellings_are_resolved_first(
        self, tmp_path: Path, _home: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A link to ``R/sub`` from outside R has no ``.git`` above its own
        spelling: the rule reads the resolved path. A home spelled through a
        link is the same home."""
        repo = tmp_path / "R"
        (repo / ".git").mkdir(parents=True)
        (repo / "sub").mkdir()
        (tmp_path / "links").mkdir()
        (tmp_path / "links" / "sub").symlink_to(repo / "sub")
        assert enclosing_repository(tmp_path / "links" / "sub") == repo.resolve()
        (_home / ".git").mkdir()
        (_home / "tree").mkdir()
        (tmp_path / "homelink").symlink_to(_home)
        monkeypatch.setenv("HOME", str(tmp_path / "homelink"))
        assert enclosing_repository(_home / "tree") == (_home / "tree").resolve()

    @pytest.mark.parametrize("entry", ["dangling link", "empty file", "empty directory"])
    def test_any_entry_named_git_counts(self, tmp_path: Path, entry: str) -> None:
        """``os.path.lexists``: whatever the entry is, even a link to nothing."""
        repo = tmp_path / "R"
        (repo / "sub").mkdir(parents=True)
        dot_git = repo / ".git"
        if entry == "dangling link":
            dot_git.symlink_to(tmp_path / "nowhere")
        elif entry == "empty file":
            dot_git.write_text("")
        else:
            dot_git.mkdir()
        assert enclosing_repository(repo / "sub") == repo.resolve()

    def test_with_no_home_no_directory_is_excepted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def no_home(cls: type) -> Path:
            raise RuntimeError("Could not determine home directory.")

        repo = tmp_path / "R"
        (repo / ".git").mkdir(parents=True)
        (repo / "sub").mkdir()
        monkeypatch.setattr(Path, "home", classmethod(no_home))
        assert enclosing_repository(repo / "sub") == repo.resolve()

    def test_a_path_entry_elsewhere_in_the_repository_is_kept_out(self, tmp_path: Path) -> None:
        """The review's trap at unit scale: ``R/sub`` named, ``R/bin`` first on
        ``PATH``. Neither ``outside_path`` nor ``resolve_outside`` uses it,
        whatever directory the caller asks about."""
        repo, userbin = tmp_path / "R", tmp_path / "userbin"
        (repo / ".git").mkdir(parents=True)
        (repo / "sub").mkdir()
        for where in (repo / "bin", userbin):
            where.mkdir()
            (where / "tool").write_text("#!/bin/sh\n")
            (where / "tool").chmod(0o755)
        env = _path(str(repo / "bin"), str(userbin))
        previous = set_analysis_root(repo / "sub")
        try:
            for asked in (None, repo / "sub"):
                assert outside_path(asked, env) == str(userbin)
                assert resolve_outside("tool", asked, env) == (str(userbin / "tool"), None)
        finally:
            restore_analysis_root(previous)
        assert resolve_outside("tool", repo / "sub", env) == (str(repo / "bin" / "tool"), None)


class TestRestoringIsRaw:
    """``restore_analysis_root`` puts back exactly what ``set_analysis_root``
    returned: the rule re-applied after the file system changed would give
    another directory. Each case declares ``top/.../R``, declares another root
    over it (as a nested run does), changes the file system, and restores."""

    def _nested(self, declared: Path, change: "Callable[[], None]",
                other: Path) -> Optional[Path]:
        outer = set_analysis_root(declared)
        try:
            kept = set_analysis_root(other)
            change()
            restore_analysis_root(kept)
            return analysis_root()
        finally:
            restore_analysis_root(outer)

    def _layout(self, tmp_path: Path) -> "tuple[Path, Path, Path]":
        top, other = tmp_path / "top", tmp_path / "other"
        repo = top / "p" / "R"
        (top / ".git").mkdir(parents=True)
        (repo / ".git").mkdir(parents=True)
        (repo / "sub").mkdir()
        other.mkdir()
        return top, repo, other

    def test_a_git_removed_during_the_run(self, tmp_path: Path) -> None:
        top, repo, other = self._layout(tmp_path)
        got = self._nested(repo / "sub", lambda: (repo / ".git").rmdir(), other)
        assert got == repo.resolve()

    def test_the_directory_deleted_during_the_run(self, tmp_path: Path) -> None:
        top, repo, other = self._layout(tmp_path)

        def delete() -> None:
            (repo / "sub").rmdir()
            (repo / ".git").rmdir()
            repo.rmdir()

        assert self._nested(repo / "sub", delete, other) == repo.resolve()

    def test_a_parent_replaced_by_a_link_during_the_run(self, tmp_path: Path) -> None:
        top, repo, other = self._layout(tmp_path)
        declared = repo.resolve()

        def relink() -> None:
            (other / "R" / ".git").mkdir(parents=True)
            (repo / "sub").rmdir()
            (repo / ".git").rmdir()
            repo.rmdir()
            (top / "p").rmdir()
            (top / "p").symlink_to(other)

        assert self._nested(repo / "sub", relink, other) == declared
