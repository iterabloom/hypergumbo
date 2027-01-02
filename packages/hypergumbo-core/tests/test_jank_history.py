# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo_core.jank.history``: one first-parent pass, split four ways.

Properties, not golden output: every commit's new code + churn + whole-file
deletion equals its numstat total; a 100% rename is 0; a merged branch counts
once; nothing (binary files, odd paths) is dropped without trace.
"""
from __future__ import annotations

import os
import shutil
import subprocess

import pytest

from hypergumbo_core.jank import history
from hypergumbo_core.jank.history import Commit, FileChange, HistoryError


def _numstat_total(repo, sha: str) -> int:
    """``added + deleted`` over the text rows git reports for one first-parent diff."""
    out = repo.git("show", "--first-parent", "--diff-merges=first-parent", "-M",
                   "--numstat", "--format=", sha)
    total = 0
    for line in out.splitlines():
        added, deleted, _ = line.split("\t", 2)
        if added != "-":
            total += int(added) + int(deleted)
    return total


def _build(repo) -> None:
    repo.lines("pkg/a.py", 10)
    repo.write_bytes("pkg/blob.bin", b"\x00\x01\x02binary")
    repo.lines("docs/notes.md", 4)
    repo.commit("create")
    repo.move("pkg/a.py", "pkg/b.py")
    repo.commit("pure move")
    repo.write("pkg/b.py", "".join(f"x{i}\n" for i in range(8)) + "new\nnew2\n")
    repo.remove("docs/notes.md")
    repo.commit("edit and delete")
    repo.git("checkout", "-q", "-b", "side")
    repo.lines("side.py", 3)
    repo.commit("on the side")
    repo.lines("side.py", 5)
    repo.commit("more on the side")
    repo.git("checkout", "-q", "main")
    repo.git("merge", "-q", "--no-ff", "-m", "merge side", "side", time=repo.clock + 10)
    repo.write("odd name\twith tab.py", "one\n")
    repo.commit("odd path")


def test_every_commit_splits_its_numstat_total_four_ways(git_repo) -> None:
    _build(git_repo)
    commits = history.read_history(git_repo.root)
    assert len(commits) == 5  # the side branch's two commits arrive as the merge
    for commit in commits:
        parts = sum(f.new_code + f.churn + f.deleted_file for f in commit.files)
        assert parts == _numstat_total(git_repo, commit.sha) == sum(f.lines for f in commit.files)
        for f in commit.files:  # each file lands in exactly one part
            assert [f.new_code, f.churn, f.deleted_file].count(0) >= 2


def test_the_split_follows_the_status(git_repo) -> None:
    _build(git_repo)
    create, move, edit, merge, odd = history.read_history(git_repo.root)
    by_path = {f.path: f for f in create.files}
    assert by_path["pkg/a.py"].new_code == 10 and by_path["pkg/a.py"].status == "A"
    # A binary file is kept, with no line counts.
    blob = by_path["pkg/blob.bin"]
    assert blob.binary and blob.added is None and blob.lines == 0
    # A pure move: renamed at 100%, nothing added or deleted, no churn.
    (moved,) = move.files
    assert (moved.status, moved.old_path, moved.path, moved.similarity) == (
        "R", "pkg/a.py", "pkg/b.py", 100)
    assert moved.lines == moved.churn == 0
    by_path = {f.path: f for f in edit.files}
    assert by_path["pkg/b.py"].churn == 4  # x8, x9 deleted; new, new2 added
    assert by_path["docs/notes.md"].deleted_file == 4
    # The merge brings the side branch's net change once, as new code.
    assert [(f.path, f.new_code) for f in merge.files] == [("side.py", 5)]
    assert [f.path for f in odd.files] == ["odd name\twith tab.py"]
    assert create.time < move.time < edit.time < merge.time < odd.time


def test_parse_reads_type_changes_unknown_letters_and_submodule_links() -> None:
    data = (
        b"\x00hgjank " + b"a" * 40 + b" 100\x00\n"
        b":100644 120000 1111111 2222222 T\x00link\x00"
        b":100644 100644 3333333 4444444 X\x00weird.py\x00"
        b":000000 160000 0000000 5555555 A\x00sub\x00"
        b"1\t1\tlink\x002\t1\tweird.py\x001\t0\tsub\x00"
        b"\x00hgjank " + b"b" * 40 + b" 200\x00"
    )
    first, empty = history.parse_log(data)
    files = {f.path: f for f in first.files}
    assert files["link"].status == "T" and files["link"].churn == 2
    assert files["weird.py"].status == "M" and files["weird.py"].churn == 3
    # A submodule link has no lines of its own, whatever numstat prints.
    assert files["sub"].binary and files["sub"].lines == 0
    assert (empty.sha, empty.time, empty.files) == ("b" * 40, 200, ())
    assert history.parse_log(b"") == []


def test_errors_are_history_errors(git_repo, tmp_path, monkeypatch) -> None:
    with pytest.raises(HistoryError, match=r"commits|HEAD"):
        history.read_history(git_repo.root)  # no commits yet
    with pytest.raises(HistoryError):
        history.read_history(tmp_path / "missing")
    monkeypatch.setattr(history, "repo_inspect_git", _raise_oserror)
    with pytest.raises(HistoryError, match="cannot run git"):
        history.read_history(git_repo.root)


def test_a_silent_failure_still_names_the_command(monkeypatch, tmp_path) -> None:
    class Done:
        returncode, stdout, stderr = 3, b"", b""

    monkeypatch.setattr(history, "repo_inspect_git", lambda *a, **k: Done())
    with pytest.raises(HistoryError, match="git log failed with exit 3"):
        history.run_git(tmp_path, "log")


def _raise_oserror(*args: object, **kwargs: object) -> None:
    raise OSError("no git here")


def test_records_are_plain_values() -> None:
    change = FileChange("p", None, "D", None, 0, 7, False)
    assert (change.new_code, change.churn, change.deleted_file) == (0, 0, 7)
    assert Commit("s", 1, (change,)).files[0] is change


class TestAPartialClone:
    """A clone the user made with ``--filter=blob:none`` holds no historical
    file contents, and the git wrapper lets git fetch nothing (analysis makes
    no network request), so the history cannot be read. The refusal says so
    in hypergumbo's words and names the way out; a full clone, or the partial
    one after the user fetched, reads. Built from a local bare repository:
    no network."""

    @staticmethod
    def _git(*args: str, env=None) -> subprocess.CompletedProcess:
        git = shutil.which("git") or "git"
        return subprocess.run([git, *args], capture_output=True, text=True, check=False, env=env)

    @pytest.fixture
    def clones(self, git_repo, tmp_path) -> dict:
        # One file rewritten in every commit: its earlier contents are blobs
        # a blob:none clone does not download (HEAD's are, at checkout).
        for i in range(3):
            git_repo.lines("m.py", 3 + i, tag=f"v{i}")
            git_repo.commit(f"c{i}", at=1_000_000 + i)
        bare = tmp_path / "upstream.git"
        assert self._git("clone", "-q", "--bare", str(git_repo.root), str(bare)).returncode == 0
        self._git("-C", str(bare), "config", "uploadpack.allowFilter", "true")
        partial = tmp_path / "partial"
        made = self._git("clone", "-q", "--filter=blob:none", f"file://{bare}", str(partial))
        assert made.returncode == 0, made.stderr
        return {"full": git_repo.root, "partial": partial}

    def test_the_trap_is_real(self, clones) -> None:
        """Control: git itself, fetching forbidden, cannot read this history."""
        plain = self._git("-C", str(clones["partial"]), "-c", "protocol.allow=never",
                          "log", "--numstat", "--format=%h",
                          env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})
        assert plain.returncode != 0 and "promisor" in plain.stderr

    def test_the_refusal_says_what_happened_and_what_to_do(self, clones) -> None:
        """git's own error stays in front; the explanation follows, with the
        fixed command and the warning that a fetch runs what the repository's
        configuration names."""
        with pytest.raises(HistoryError) as refused:
            history.read_history(clones["partial"])
        message = str(refused.value)
        first, _, advice = message.partition("\nThis repository's configuration")
        assert "promisor" in first and "fatal:" in first
        assert "may be a partial clone" in advice and "makes no network request" in advice
        assert "`git fetch --refetch --no-filter` inside it" in advice
        assert "trust its remotes" in advice and "starts the programs" in advice
        assert "origin" not in advice

    def test_a_full_clone_reads(self, clones) -> None:
        assert len(history.read_history(clones["full"])) == 3

    def test_the_way_out_it_names_works(self, clones) -> None:
        # git repacks after a --refetch, in the background by default, and
        # takes the old packs away under whoever reads them meanwhile.
        fetched = self._git("-C", str(clones["partial"]), "-c", "gc.autoDetach=false",
                            "-c", "maintenance.autoDetach=false", "fetch", "-q", "--refetch",
                            "--no-filter", "origin")
        assert fetched.returncode == 0, fetched.stderr
        assert len(history.read_history(clones["partial"])) == 3

    def test_jank_exits_2_with_the_message(self, clones, monkeypatch, capsys) -> None:
        from hypergumbo_core.cli import main

        monkeypatch.setenv("XDG_CACHE_HOME", str(clones["partial"].parent / "cache"))
        assert main(["jank", str(clones["partial"])]) == 2
        err = capsys.readouterr().err
        assert err.startswith("hypergumbo jank: ") and "may be a partial clone" in err

    @pytest.mark.parametrize(("config", "names"), [
        (b"extensions.partialclone\nupstream\0", True),
        (b"remote.origin.promisor\nfalse\0remote.mirror.promisor\ntrue\0", True),
        (b"remote.a b.promisor\ntrue\0", True),
        (b"remote.origin.promisor\nfalse\0", False),
    ])
    def test_whether_a_promisor_is_named(self, monkeypatch, tmp_path, config, names) -> None:
        """An older git marks a partial clone with ``extensions.partialclone``;
        a remote set ``promisor = false`` is not one."""
        class Done:
            returncode, stdout, stderr = 0, config, b""

        monkeypatch.setattr(history, "repo_inspect_git", lambda *a, **k: Done())
        assert history._names_a_promisor(tmp_path) is names


class TestTheMessageCarriesNothingTheRepositoryWrote:
    """The second review's MEDIUM 2: the advice was built from the
    repository's configuration (a remote named ``$(...)``, an
    ``extensions.partialclone`` value holding ESC) and printed raw. Each
    repository below names a promisor and has HEAD on a missing branch, so
    every read fails."""

    @staticmethod
    def _repo(git_repo, key: str, value: str):
        git_repo.lines("m.py", 3)
        git_repo.commit("c0", at=1_000_000)
        git = shutil.which("git") or "git"
        for args in (["config", key, value], ["symbolic-ref", "HEAD", "refs/heads/nope"]):
            done = subprocess.run([git, "-C", str(git_repo.root), *args], capture_output=True)
            assert done.returncode == 0, done.stderr
        return git_repo.root

    @pytest.mark.parametrize(("key", "value", "planted"), [
        ("remote.$(touch marker).promisor", "true", "$(touch marker)"),
        ("extensions.partialclone", "origin\x1b[2Kgone", "\x1b"),
    ])
    def test_the_message_holds_neither(self, git_repo, monkeypatch, capsys, tmp_path,
                                       key: str, value: str, planted: str) -> None:
        from hypergumbo_core.cli import main

        repo = self._repo(git_repo, key, value)
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        assert main(["jank", str(repo)]) == 2
        err = capsys.readouterr().err
        assert "may be a partial clone" in err
        assert planted not in err
        assert "\x1b" not in err
        assert "nope" in err  # git's own reason is kept

    def test_git_s_error_is_shown_not_obeyed(self, git_repo, monkeypatch, capsys,
                                             tmp_path) -> None:
        """A ref name cannot hold ESC, but a config key error quotes the
        value: whatever git prints, ESC reaches the terminal as text."""
        from hypergumbo_core.cli import main

        repo = self._repo(git_repo, "extensions.partialclone", "x")
        monkeypatch.setattr(history, "repo_inspect_git", lambda *a, **k: type(
            "Done", (), {"returncode": 128, "stdout": b"", "stderr": b"fatal: bad \x1b[31m\n"})())
        monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        assert main(["jank", str(repo)]) == 2
        err = capsys.readouterr().err
        assert "\x1b" not in err and "fatal: bad \\x1b[31m" in err
