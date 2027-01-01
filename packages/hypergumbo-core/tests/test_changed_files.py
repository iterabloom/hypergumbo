# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/changed_files.py
"""``changes_since``: which files and lines differ from a commit, in real repositories."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hypergumbo_core import changed_files
from hypergumbo_core.changed_files import ChangesError, changed_lines, changes_since


class Repo:
    """A git repository to change."""

    def __init__(self, root: Path, *init: str) -> None:
        self.root = root
        root.mkdir(exist_ok=True)
        self.git("init", "-q", "-b", "main", *init)

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com",  # noqa: S607
             "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.root, check=True, capture_output=True, text=True).stdout.strip()

    def write(self, **files: str) -> None:
        """``a__b_py="..."`` would be unreadable, so names come as ``{"a/b.py": ...}``."""
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())

    def commit(self, **files: str) -> str:
        self.write(**files)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "c", "--allow-empty")
        return self.git("rev-parse", "HEAD")

    def changed(self, since: str = "HEAD", below: str = ".") -> dict[str, tuple]:
        found = changes_since((self.root / below).resolve(), since)
        return {f.path: (f.status, f.lines, f.gaps) for f in found.files}


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    return Repo(tmp_path / "repo")


def test_what_differs_from_the_last_commit(repo: Repo) -> None:
    first = repo.commit(**{
        "same.py": "a = 1\n", "edited.py": "a = 1\nb = 2\nc = 3\n", "gone.py": "x = 1\n",
        "shorter.py": "a = 1\nb = 2\n", "picture.png": "x", "__pycache__/i.py": "1",
    })
    repo.write(**{"edited.py": "a = 1\nb = 5\nc = 3\nd = 4\n", "new.py": "n = 1\nm = 2\n",
                  "shorter.py": "a = 1\n"})
    for name in ("gone.py", "picture.png", "__pycache__/i.py"):
        (repo.root / name).unlink()
    assert repo.changed() == {
        "edited.py": ("edited", ((2, 2), (4, 4)), ()),
        "gone.py": ("deleted", (), ()),
        "new.py": ("added", ((1, 2),), ()),
        "shorter.py": ("edited", (), (1,)),
    }
    found = changes_since(repo.root, "HEAD")
    assert found.commit == first
    by_path = {f.path: f for f in found.files}
    assert by_path["gone.py"].old == b"x = 1\n" and by_path["gone.py"].new is None
    assert by_path["new.py"].old is None and by_path["new.py"].new == b"n = 1\nm = 2\n"
    assert by_path["edited.py"].old == b"a = 1\nb = 2\nc = 3\n"
    assert {p for p, f in by_path.items() if f.lost_lines} == {"edited.py", "gone.py", "shorter.py"}


def test_nothing_changed_staged_or_ignored(repo: Repo) -> None:
    repo.commit(**{"a.py": "a = 1\n", ".gitignore": "made.py\n"})
    repo.write(**{"made.py": "m = 1\n"})
    assert repo.changed() == {}
    repo.write(**{"a.py": "a = 2\n"})
    repo.git("add", "a.py")
    assert repo.changed() == {"a.py": ("edited", ((1, 1),), ())}


def test_a_branch_is_compared_with_where_it_began(repo: Repo) -> None:
    began = repo.commit(**{"a.py": "a = 1\n", "b.py": "b = 1\n"})
    repo.git("checkout", "-q", "-b", "mine")
    repo.commit(**{"a.py": "a = 2\n"})
    repo.git("checkout", "-q", "main")
    repo.commit(**{"b.py": "b = 9\n"})
    repo.git("checkout", "-q", "mine")
    repo.write(**{"c.py": "c = 1\n"})
    assert set(repo.changed("main")) == {"a.py", "c.py"}
    assert changes_since(repo.root, "main").commit == began


def test_a_folder_of_the_repository(repo: Repo) -> None:
    repo.commit(**{"a.py": "a = 1\n", "in/b.py": "b = 1\n", "in/gone.py": "g = 1\n"})
    repo.write(**{"a.py": "a = 2\n", "in/b.py": "b = 2\n"})
    (repo.root / "in/gone.py").unlink()
    assert repo.changed(below="in") == {
        "b.py": ("edited", ((1, 1),), ()), "gone.py": ("deleted", (), ())}


def test_other_line_ends_are_no_change(repo: Repo) -> None:
    repo.commit(**{"a.py": "a = 1\nb = 2\n"})
    repo.write(**{"a.py": "a = 1\r\nb = 2\r\n"})
    assert repo.changed() == {}


def test_a_repository_with_the_longer_hash(tmp_path: Path) -> None:
    repo = Repo(tmp_path / "long", "--object-format=sha256")
    repo.commit(**{"a.py": "a = 1\n", "b.py": "b = 1\n"})
    repo.write(**{"b.py": "b = 2\n"})
    assert repo.changed() == {"b.py": ("edited", ((1, 1),), ())}


def test_no_program_of_the_repository_runs(repo: Repo, tmp_path: Path) -> None:
    """``git diff`` and ``git status`` run the clean filter; nothing here does."""
    repo.commit(**{"a.py": "a = 1\n", ".gitattributes": "*.py filter=mine diff=mine\n"})
    ran = tmp_path / "ran"
    for key in ("filter.mine.clean", "filter.mine.smudge", "diff.mine.textconv", "core.fsmonitor"):
        repo.git("config", key, f"touch {ran}; cat")
    repo.write(**{"a.py": "a = 2\n"})
    ran.unlink(missing_ok=True)
    assert repo.changed() == {"a.py": ("edited", ((1, 1),), ())}
    assert not ran.exists()
    repo.git("diff")
    assert ran.exists(), "the trap does not work, so the test shows nothing"


@pytest.mark.parametrize("since", ["nowhere", "--all", "HEAD:a.py", ""])
def test_a_name_that_is_no_commit(repo: Repo, since: str) -> None:
    repo.commit(**{"a.py": "a = 1\n"})
    with pytest.raises(ChangesError, match="names no commit here"):
        changes_since(repo.root, since)


def test_a_path_that_leads_out_of_the_tree(repo: Repo) -> None:
    """git makes no such tree itself, and reads one it is given."""
    blob = repo.git("rev-parse", f"{repo.commit(**{'a.py': 'a = 1'})}:a.py")

    def tree(mode: str, kind: str, made: str, name: str) -> str:
        return subprocess.run(
            ["git", "mktree"], input=f"{mode} {kind} {made}\t{name}\n",  # noqa: S607
            cwd=repo.root, check=True, capture_output=True, text=True).stdout.strip()

    up = tree("040000", "tree", tree("100644", "blob", blob, "evil.py"), "..")
    commit = repo.git("commit-tree", up, "-m", "c")
    assert "../evil.py" in repo.git("ls-tree", "-r", "--name-only", commit)
    assert changed_files._committed(repo.root, commit) == {}


def test_no_commit_to_compare_with(repo: Repo, tmp_path: Path) -> None:
    with pytest.raises(ChangesError, match="is it a git repository with a commit"):
        changes_since(repo.root, "HEAD")
    (tmp_path / "plain").mkdir()
    with pytest.raises(ChangesError, match="is it a git repository with a commit"):
        changes_since(tmp_path / "plain", "HEAD")


def test_histories_that_never_met(repo: Repo) -> None:
    repo.commit(**{"a.py": "a = 1\n"})
    repo.git("checkout", "-q", "--orphan", "other")
    repo.commit(**{"a.py": "a = 2\n"})
    with pytest.raises(ChangesError, match="no commit in common"):
        changes_since(repo.root, "main")


def test_many_files_are_asked_for_in_parts(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(changed_files, "_PER_COMMAND", 2)
    names = [f"f{n}.py" for n in range(5)]
    repo.commit(**{name: f"old = '{name}'\n" for name in names})
    repo.write(**dict.fromkeys(names, "new = 1\n"))
    found = changes_since(repo.root, "HEAD").files
    assert [(f.path, f.old) for f in found] == [(n, f"old = '{n}'\n".encode()) for n in names]


def test_a_file_not_returned_whole(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    repo.commit(**{"a.py": "a = 1\n"})
    repo.write(**{"a.py": "a = 2\n"})
    real = changed_files._repo_git
    monkeypatch.setattr(changed_files, "_repo_git", lambda root, args: (
        (0, b"short") if args[0] == "show" else real(root, args)))
    with pytest.raises(ChangesError, match="did not return the files"):
        changes_since(repo.root, "HEAD")


def test_a_file_that_cannot_be_read_is_passed_over(
    repo: Repo, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo.commit(**{"a.py": "a = 1\n", "b.py": "b = 1\n"})
    repo.write(**{"a.py": "a = 2\n", "b.py": "b = 2\n"})
    real = Path.read_bytes

    def read(path: Path) -> bytes:
        if path.name == "a.py":
            raise PermissionError(path)
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    assert set(repo.changed()) == {"b.py"}


@pytest.mark.parametrize(("old", "new", "said"), [
    ("a\nb\n", "a\n\n\nb\n", ((), (), False)),
    ("a\nb\n", "a  \nb\n", ((), (), False)),
    ("a\nb\n", "b\n", ((), (0,), True)),
    ("a\nb\nc\n", "a\nx\ny\nc\n", (((2, 3),), (), True)),
    ("a\nb\nc\nd\ne\n", "a\nB\nc\ne\n", (((2, 2),), (3,), True)),
    ("", "a\n", (((1, 1),), (), False)),
    ("a\n", "", ((), (0,), True)),
])
def test_changed_lines(old: str, new: str, said: tuple) -> None:
    assert changed_lines(old.encode(), new.encode()) == said
